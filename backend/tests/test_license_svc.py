"""License service (Task 2): install id, stored license, trusted date, drawer hold, CLI.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Safe to run twice on the same database: it removes its own license.*
settings and its own marked rows first. Run (inside the backend image, with
`cryptography` installed):

    FLASK_APP=wsgi.py python -m tests.test_license_svc

Every `now` is injected and lies in the future of the real rows other tests
wrote, so their tickets never trigger the clock check here.
"""
import base64
import json
import logging
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding, NoEncryption, PrivateFormat,
)
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.setting import Setting  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import license_core as lc  # noqa: E402
from app.services import license_key  # noqa: E402

VECTORS = json.loads((Path(__file__).parent / 'fixtures' / 'license_test_vectors.json').read_text())
PRIV, PUB = VECTORS['test_private_key_b64'], VECTORS['test_public_key_b64']
MARK = 'license-svc-test'
PENDING_KEY = 'license-test.pending'
UTC = timezone.utc

passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def scalar(sql, **kw):
    return db.session.execute(text(sql), kw).scalar()


def setting(key):
    db.session.rollback()
    return scalar('SELECT value FROM settings WHERE key = :k', k=key)


def zulu(dt):
    return dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def make_code(install, paid_until, issued_at, license_id=None, key=PRIV):
    return lc.sign({
        'v': 1,
        'license_id': license_id or f'lic-{uuid.uuid4()}',
        'bar_id': 'bar-test',
        'bar_name': 'Bar de Prueba',
        'install_id': install,
        'plan': 'standard',
        'issued_at': zulu(issued_at),
        'paid_until': paid_until.isoformat() if paid_until else None,
        'grace_days': 14,
        'readonly_days': 30,
    }, key)


def other_private_key_b64():
    raw = Ed25519PrivateKey.generate().private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return base64.b64encode(raw).decode('ascii')


class _ErrorLines(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


NO_KEY_LINE = 'license: no public key configured; every install will be unlicensed'
_errors = _ErrorLines()
logging.getLogger('app').addHandler(_errors)   # create_app logs on 'app'
license_key.PUBLIC_KEYS = []                 # as a release without the real key
app = create_app()
check('3c startup with no public key logs one ERROR line (and does not fail)',
      _errors.lines.count(NO_KEY_LINE) == 1, _errors.lines)
_errors.lines.clear()
license_key.PUBLIC_KEYS = [PUB]   # the service must read this at call time
create_app()
check('3c startup with a public key logs no such line', NO_KEY_LINE not in _errors.lines, _errors.lines)
logging.getLogger('app').removeHandler(_errors)
app.config['TESTING'] = True

with app.app_context():
    from app.services import license_svc, venue_svc

    TZ = venue_svc.bar_tz()
    ORIG_LATEST = license_svc._latest_activity

    def midnight(d):
        """00:00 local of day d, as a UTC instant."""
        return datetime.combine(d, time(0), tzinfo=TZ).astimezone(UTC)

    def at(d, hours):
        return midnight(d) + timedelta(hours=hours)

    def reset_license_state():
        db.session.rollback()
        db.session.execute(text(
            "DELETE FROM settings WHERE key IN "
            "('license.code', 'license.first_unlicensed_at', 'license.max_seen_at', "
            "'license.seen_wall_at', 'license.jump_from', 'license.jump_to')"))
        db.session.execute(text('DELETE FROM tickets WHERE notes = :m'), {'m': MARK})
        db.session.execute(text('DELETE FROM cash_sessions WHERE notes = :m'), {'m': MARK})
        db.session.commit()
        license_svc.clear_cache()

    def apply_err(code, now=None):
        try:
            license_svc.apply(code, now=now)
        except lc.LicenseError as exc:
            return exc.code
        return None

    admin = User.query.filter_by(role='ADMIN').first()

    def insert_ticket(ts):
        db.session.execute(text(
            "INSERT INTO tickets (id, status, opened_by, opened_at, closed_at, ticket_type, notes) "
            "VALUES (:id, 'CLOSED', :u, :ts, :ts, 'TABLE', :m)"),
            {'id': str(uuid.uuid4()), 'u': admin.id, 'ts': ts, 'm': MARK})
        db.session.commit()

    def open_drawer(opened_at):
        sid = str(uuid.uuid4())
        db.session.execute(text(
            "INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at, notes) "
            "VALUES (:id, :d, 'OPEN', 0, :u, :ts, :m)"),
            {'id': sid, 'd': opened_at.astimezone(TZ).date(), 'u': admin.id, 'ts': opened_at, 'm': MARK})
        db.session.commit()
        return sid

    def walk(start, end, step=timedelta(hours=12)):
        """Checks every `step` from start (exclusive) to end (inclusive), as a running
        bar makes them. Days skipped without any check look like a clock jump."""
        t = start
        while t + step < end:
            t += step
            license_svc.status(now=t)
        return license_svc.status(now=end)

    def close_drawer(sid, closed_at):
        db.session.execute(text(
            "UPDATE cash_sessions SET status = 'CLOSED', closed_at = :ts WHERE id = :id"),
            {'id': sid, 'ts': closed_at})
        db.session.commit()

    # Other suite tests may leave a drawer OPEN. Close those for this test and
    # put them back at the end, so "drawer closed" really means closed.
    reset_license_state()
    foreign_open = [r[0] for r in db.session.execute(text(
        "SELECT id FROM cash_sessions WHERE status = 'OPEN'")).fetchall()]
    if foreign_open:
        db.session.execute(text("UPDATE cash_sessions SET status = 'CLOSED' WHERE id = ANY(:ids)"),
                           {'ids': foreign_open})
        db.session.commit()

    real_now = datetime.now(UTC)
    D0 = (real_now + timedelta(days=30)).astimezone(TZ).date()

    try:
        # ── 2.1 install id ──────────────────────────────────────────────────
        id1 = license_svc.install_id()
        id2 = license_svc.install_id()
        license_svc.clear_cache()
        id3 = license_svc.install_id()
        check('2.1a install_id is a uuid', bool(id1) and str(uuid.UUID(id1)) == id1, id1)
        check('2.1b install_id stable across calls', id1 == id2 == id3)
        check('2.1c install_id stored in settings', setting('license.install_id') == id1)
        IID = id1

        # ── 2.2 apply ───────────────────────────────────────────────────────
        reset_license_state()
        now22 = at(D0, 12)
        issued22 = at(D0, 11)
        good = make_code(IID, D0 + timedelta(days=100), issued22, license_id='lic-22')
        st = license_svc.apply(good, now=now22)
        check('2.2a apply accepts a code for this install', st['stage'] == 'ok', st)
        check('2.2b status carries the license fields',
              st['license_id'] == 'lic-22' and st['install_id'] == IID
              and st['paid_until'] == (D0 + timedelta(days=100)).isoformat()
              and st['bar_name'] == 'Bar de Prueba' and st['perpetual'] is False
              and st['clock_behind'] is False and st['days_left'] == 100 - 13, st)
        stored = setting('license.code')
        check('2.2c code stored', stored == good)
        check('2.2d max_seen_at reset to max(now, issued_at)',
              setting('license.max_seen_at') == zulu(now22), setting('license.max_seen_at'))

        other = make_code(str(uuid.uuid4()), D0 + timedelta(days=200), at(D0, 11.5))
        check('2.2e other install -> LICENSE_OTHER_INSTALL',
              apply_err(other, now22) == 'LICENSE_OTHER_INSTALL')
        older = make_code(IID, D0 + timedelta(days=300), at(D0, 10))
        check('2.2f older issued_at -> LICENSE_OLDER', apply_err(older, now22) == 'LICENSE_OLDER')
        same_time = make_code(IID, D0 + timedelta(days=300), issued22)
        check('2.2g same issued_at -> LICENSE_OLDER', apply_err(same_time, now22) == 'LICENSE_OLDER')
        st = license_svc.apply('  ' + good + '\n', now=now22)
        check('2.2h re-pasting the exact stored code -> success, nothing changed',
              st['stage'] == 'ok' and st['license_id'] == 'lic-22' and setting('license.code') == good
              and setting('license.max_seen_at') == zulu(now22), st)
        check('2.2i garbage -> LICENSE_INVALID', apply_err('hola, aqui va mi codigo', now22) == 'LICENSE_INVALID')
        forged = make_code(IID, D0 + timedelta(days=300), at(D0, 11.9), key=other_private_key_b64())
        check('2.2j signed with another key -> LICENSE_INVALID', apply_err(forged, now22) == 'LICENSE_INVALID')
        license_key.PUBLIC_KEYS = []
        newer_unverifiable = make_code(IID, D0 + timedelta(days=300), at(D0, 11.9))
        check('2.2k no public key configured -> LICENSE_INVALID',
              apply_err(newer_unverifiable, now22) == 'LICENSE_INVALID')
        license_key.PUBLIC_KEYS = [PUB]
        check('2.2l refused codes leave the stored code alone', setting('license.code') == good)
        perpetual = make_code(IID, None, at(D0, 11.95), license_id='lic-22p')
        wrapped = '\n  ' + perpetual[:40] + '​' + perpetual[40:] + '  \n'
        st = license_svc.apply(wrapped, now=now22)
        check('2.2m newer perpetual code (with WhatsApp junk) accepted',
              st['stage'] == 'ok' and st['perpetual'] is True and st['license_id'] == 'lic-22p'
              and st['days_left'] is None, st)
        check('2.2n stored code is the cleaned text', setting('license.code') == perpetual)

        # ── 2.3 first_unlicensed ────────────────────────────────────────────
        reset_license_state()
        st = license_svc.status(now=at(D0, 12))
        check('2.3a no license -> activation, 14 days',
              st['stage'] == 'activation' and st['days_left'] == 14 and st['license_id'] is None, st)
        check('2.3b first_unlicensed_at stored as the local date',
              setting('license.first_unlicensed_at') == D0.isoformat(), setting('license.first_unlicensed_at'))
        st = license_svc.status(now=at(D0 + timedelta(days=5), 12))
        check('2.3c five days later: 9 days left', st['stage'] == 'activation' and st['days_left'] == 9, st)
        check('2.3d first_unlicensed_at not moved', setting('license.first_unlicensed_at') == D0.isoformat())
        st = license_svc.status(now=at(D0 + timedelta(days=14), 1))
        check('2.3e day 14, drawer closed -> read_only', st['stage'] == 'read_only', st)
        check('2.3f still recorded once', setting('license.first_unlicensed_at') == D0.isoformat())
        reset_license_state()
        license_svc.apply(make_code(IID, D0 + timedelta(days=100), at(D0, 11)), now=at(D0, 12))
        license_svc.status(now=at(D0, 13))
        check('2.3g with a license, first_unlicensed_at is not written',
              setting('license.first_unlicensed_at') is None)

        # ── 2.4 clock turned back ───────────────────────────────────────────
        reset_license_state()
        D1 = D0 + timedelta(days=60)
        T = at(D1, 12)                       # latest ticket: noon of D1
        paid24 = D1 - timedelta(days=1)      # D1 is the first day of grace
        license_svc.apply(make_code(IID, paid24, at(D1 - timedelta(days=10), 11)),
                          now=at(D1 - timedelta(days=10), 12))
        walk(at(D1 - timedelta(days=10), 12), T)   # the bar ran every day; a check ran at T
        insert_ticket(T)
        behind = T - timedelta(days=3)
        honest_stage = lc.compute_stage(payload={'paid_until': paid24.isoformat(), 'grace_days': 14,
                                                 'readonly_days': 30},
                                        today=behind.astimezone(TZ).date(), first_unlicensed=None)[0]
        st = license_svc.status(now=behind)
        check('2.4a clock 3 days behind the latest ticket -> clock_behind', st['clock_behind'] is True, st)
        check('2.4b stage computed from max_seen_at (grace), not from the clock (warning)',
              st['stage'] == 'grace' and honest_stage == 'warning', f"{st['stage']} vs clock {honest_stage}")
        check('2.4c max_seen_at stored', setting('license.max_seen_at') == zulu(T), setting('license.max_seen_at'))
        st = license_svc.status(now=T - timedelta(hours=2))
        check('2.4d clock 2 hours behind -> not flagged', st['clock_behind'] is False and st['stage'] == 'grace', st)
        # Backstop: with no max_seen_at stored (first start on an existing bar, or
        # the row was deleted), the latest ticket alone gives the trusted date.
        db.session.execute(text("DELETE FROM settings WHERE key = 'license.max_seen_at'"))
        db.session.commit()
        st = license_svc.status(now=behind)
        check('2.4e no max_seen_at stored: the latest ticket alone flags the clock',
              st['clock_behind'] is True and st['stage'] == 'grace', st)
        check('2.4f ...and seeds max_seen_at from it', setting('license.max_seen_at') == zulu(T),
              setting('license.max_seen_at'))

        # ── 2.5 newer license with the clock fixed clears clock_behind ──────
        ahead = T + timedelta(days=20)       # the clock was set 20 days ahead...
        license_svc.status(now=ahead)
        insert_ticket(ahead)                 # ...and a night was sold with it
        walk(ahead, ahead + timedelta(hours=49))   # ...and it ran 2 days: no longer a glitch
        fixed = T + timedelta(days=1)        # then someone fixed the clock
        st = license_svc.status(now=fixed)
        check('2.5a fixed clock still behind max_seen_at -> flagged, stricter stage',
              st['clock_behind'] is True and st['stage'] == 'read_only', st)
        renew = make_code(IID, D1 + timedelta(days=200), fixed - timedelta(hours=1), license_id='lic-25')
        st = license_svc.apply(renew, now=fixed)
        check('2.5b newer license clears clock_behind and recovers',
              st['clock_behind'] is False and st['stage'] == 'ok' and st['license_id'] == 'lic-25', st)
        check('2.5c max_seen_at reset to now', setting('license.max_seen_at') == zulu(fixed),
              setting('license.max_seen_at'))
        st = license_svc.status(now=fixed + timedelta(minutes=5))
        check('2.5d the ticket written with the wrong clock does not bring the flag back',
              st['clock_behind'] is False and st['stage'] == 'ok', st)
        # Clock turned back 3 days, then the same code pasted again: a reset would
        # lower max_seen_at to issued_at; the no-op paste must not.
        st = license_svc.apply(renew, now=fixed - timedelta(days=3))
        check('2.5e re-pasting the same code succeeds but does not reset max_seen_at',
              st['license_id'] == 'lic-25' and st['clock_behind'] is True
              and setting('license.max_seen_at') == zulu(fixed + timedelta(minutes=5)),
              f"{st} {setting('license.max_seen_at')}")
        check('2.5f a different code with the same issued_at is still LICENSE_OLDER',
              apply_err(make_code(IID, D1 + timedelta(days=900), fixed - timedelta(hours=1)),
                        fixed + timedelta(minutes=6)) == 'LICENSE_OLDER')

        # ── 2.6 never mid-shift: drawer hold ────────────────────────────────
        reset_license_state()
        D2 = D1 + timedelta(days=30)
        paid26 = D2 - timedelta(days=15)     # grace ends D2-1; read_only starts D2
        b = midnight(D2)
        license_svc.apply(make_code(IID, paid26, b - timedelta(days=3)), now=b - timedelta(days=3, hours=-1))
        st = walk(b - timedelta(days=3, hours=-1), b + timedelta(hours=10))
        check('2.6a drawer closed at boundary+10h -> read_only immediately',
              st['stage'] == 'read_only' and st['drawer_hold'] is False, st)
        sid = open_drawer(b - timedelta(hours=6))
        st = license_svc.status(now=b + timedelta(hours=10))
        check('2.6b drawer OPEN at boundary+10h -> stays grace', st['stage'] == 'grace' and st['drawer_hold'] is True, st)
        st = license_svc.status(now=b + timedelta(hours=35))
        check('2.6c drawer OPEN at boundary+35h -> still grace', st['stage'] == 'grace', st)
        st = license_svc.status(now=b + timedelta(hours=37))
        check('2.6d drawer OPEN at boundary+37h -> read_only', st['stage'] == 'read_only' and st['drawer_hold'] is False, st)
        L = midnight(D2 + timedelta(days=30))   # read_only -> locked
        st = walk(b + timedelta(hours=37), L + timedelta(hours=5))
        check('2.6e drawer OPEN across the lock boundary -> stays read_only', st['stage'] == 'read_only', st)
        st = license_svc.status(now=L + timedelta(hours=37))
        check('2.6f ...and locks after 36 h', st['stage'] == 'locked', st)
        close_drawer(sid, L + timedelta(hours=37, minutes=30))
        st = license_svc.status(now=L + timedelta(hours=38))
        check('2.6g drawer closed -> locked', st['stage'] == 'locked', st)
        # No license at all (Bola 8 the night this ships): activation -> read_only waits too.
        reset_license_state()
        D3 = D2 + timedelta(days=60)
        license_svc.status(now=at(D3, 12))
        walk(at(D3, 12), at(D3 + timedelta(days=13), 19))
        open_drawer(at(D3 + timedelta(days=13), 20))
        st = walk(at(D3 + timedelta(days=13), 19), at(D3 + timedelta(days=14), 3))
        check('2.6h unlicensed, drawer OPEN when activation ends -> stays activation',
              st['stage'] == 'activation' and st['drawer_hold'] is True, st)
        st = walk(at(D3 + timedelta(days=14), 3), at(D3 + timedelta(days=15), 13))
        check('2.6i ...read_only after 36 h', st['stage'] == 'read_only', st)

        # ── 2.12 clock set far AHEAD, then corrected (anchor rule) ──────────
        D4 = D3 + timedelta(days=60)
        R = at(D4, 22)                       # real time: 22:00, mid-shift
        J = R + timedelta(days=365 * 75 + 18)   # the clock jumps ~75 years ahead
        paid212 = D4 + timedelta(days=40)    # 'ok' at R; long expired at J

        def setup_212(perpetual=False):
            reset_license_state()
            license_svc.apply(make_code(IID, None if perpetual else paid212, R - timedelta(hours=1)),
                              now=R - timedelta(minutes=30))
            license_svc.status(now=R)

        setup_212(perpetual=True)
        st_j = license_svc.status(now=J)
        st = license_svc.status(now=R + timedelta(hours=1))
        check('2.12a perpetual license: clock +75 years and back -> still ok',
              st_j['stage'] == 'ok' and st['stage'] == 'ok', f'{st_j} {st}')

        setup_212()
        st_j = license_svc.status(now=J)
        check('2.12b0 dated license with the clock at +75 years -> locked (the clock says so)',
              st_j['stage'] == 'locked', st_j)
        check('2.12b1 the jump is recorded: jump_from = old max_seen_at, jump_to = now',
              setting('license.jump_from') == zulu(R) and setting('license.jump_to') == zulu(J),
              f"{setting('license.jump_from')} {setting('license.jump_to')}")
        st = license_svc.status(now=R + timedelta(hours=1))
        check('2.12b clock put back to real time -> not flagged, stage from real time',
              st['clock_behind'] is False and st['stage'] == 'ok' and st['days_left'] == 40 - 13, st)
        check('2.12b2 ...max_seen_at back to real time, anchor deleted',
              setting('license.max_seen_at') == zulu(R + timedelta(hours=1))
              and setting('license.jump_from') is None and setting('license.jump_to') is None,
              f"{setting('license.max_seen_at')} {setting('license.jump_from')}")

        setup_212()
        license_svc.status(now=J)
        walk(J, J + timedelta(hours=49))     # the jumped clock ran more than 2 days
        check('2.12c0 anchor expires once the jumped clock ran 48 h',
              setting('license.jump_from') is None and setting('license.jump_to') is None)
        st = license_svc.status(now=R + timedelta(hours=1))
        check('2.12c after the anchor expired, going back IS flagged',
              st['clock_behind'] is True and st['stage'] == 'locked', st)

        setup_212()
        license_svc.status(now=J)
        st = license_svc.status(now=R - timedelta(days=2))
        check('2.12d rollback below jump_from - 24 h is still flagged', st['clock_behind'] is True, st)
        st = license_svc.status(now=R - timedelta(hours=23))
        check('2.12d2 ...but inside jump_from - 24 h the jump is forgiven',
              st['clock_behind'] is False and st['stage'] == 'ok', st)

        setup_212()
        sid212 = open_drawer(R - timedelta(hours=4))
        st = license_svc.status(now=J)
        check('2.12e drawer open at the jump -> earlier stage held',
              st['stage'] == 'ok' and st['drawer_hold'] is True, st)
        st = walk(J, J + timedelta(hours=35))
        check('2.12e2 ...still held 35 h after the jump', st['stage'] == 'ok' and st['drawer_hold'] is True, st)
        st = license_svc.status(now=J + timedelta(hours=37))
        check('2.12e3 ...not held 37 h after the jump', st['stage'] == 'locked' and st['drawer_hold'] is False, st)
        close_drawer(sid212, J + timedelta(hours=38))

        setup_212()
        license_svc.status(now=J)
        had_anchor = setting('license.jump_to') == zulu(J)
        st = license_svc.apply(make_code(IID, paid212 + timedelta(days=30), R, license_id='lic-212f'),
                               now=R + timedelta(hours=1))
        check('2.12f apply() of a newer code deletes the anchor',
              had_anchor and setting('license.jump_from') is None and setting('license.jump_to') is None
              and st['stage'] == 'ok' and st['clock_behind'] is False, st)

        # ── 2.13 clock turned BACK: the trusted date keeps moving ───────────
        reset_license_state()
        D5 = D4 + timedelta(days=60)
        R5 = at(D5, 12)
        paid213 = D5 + timedelta(days=1)     # warning at R5; grace from D5+2
        license_svc.apply(make_code(IID, paid213, R5 - timedelta(hours=1)), now=R5 - timedelta(minutes=30))
        license_svc.status(now=R5)
        back = R5 - timedelta(days=3)
        st = license_svc.status(now=back)
        check('2.13a clock set back 3 days -> flagged, stage from the trusted date',
              st['clock_behind'] is True and st['stage'] == 'warning', st)
        seen = [setting('license.max_seen_at')]
        t = back
        for i in range(20):                  # 10 days of checks with the wrong clock
            t += timedelta(hours=12)
            st = license_svc.status(now=t)
            seen.append(setting('license.max_seen_at'))
            if i == 3:                       # 2 days in: the clock still shows a day before R5
                check('2.13a2 two days later the trusted date moved 2 days (not frozen): grace',
                      setting('license.max_seen_at') == zulu(R5 + timedelta(days=2))
                      and st['stage'] == 'grace' and st['clock_behind'] is True,
                      f"{setting('license.max_seen_at')} {st}")
        check('2.13b after 10 days of checks the trusted date moved 10 days',
              setting('license.max_seen_at') == zulu(R5 + timedelta(days=10)), setting('license.max_seen_at'))
        check('2.13c ...and the stage moved with it (grace), still flagged',
              st['stage'] == 'grace' and st['clock_behind'] is True, st)
        st = license_svc.status(now=t - timedelta(days=2))
        seen.append(setting('license.max_seen_at'))
        check('2.13d a backwards jump between two checks never lowers the trusted date',
              seen == sorted(seen) and setting('license.max_seen_at') == zulu(R5 + timedelta(days=10))
              and st['stage'] == 'grace', seen[-3:])
        st = license_svc.status(now=t - timedelta(days=2) + timedelta(hours=12))
        check('2.13e ...and the next check moves it on by the real elapsed time only',
              setting('license.max_seen_at') == zulu(R5 + timedelta(days=10, hours=12)),
              setting('license.max_seen_at'))

        # ── 2.14 clock games over many days: the trusted date keeps real pace ─
        D6 = D5 + timedelta(days=60)
        M = at(D6, 12)
        HOUR = timedelta(hours=1)
        paid214 = D6 + timedelta(days=5)     # warning at M; grace from D6+6

        def max_seen():
            return license_svc._parse_ts(setting('license.max_seen_at'))

        def stage_at(instant, paid):
            return lc.compute_stage(payload={'paid_until': paid.isoformat()},
                                    today=instant.astimezone(TZ).date(), first_unlicensed=None)[0]

        def setup_214(paid):
            reset_license_state()
            license_svc.apply(make_code(IID, paid, M - HOUR), now=M - timedelta(minutes=30))
            return license_svc.status(now=M)

        # 2.14a anchor loop: jump just past the tolerance, then back to M-23 h, every ~22 h.
        st0 = setup_214(paid214)
        clock = M - timedelta(hours=23)
        real = M
        while real < M + timedelta(days=10):
            for _ in range(22):
                real += HOUR
                clock += HOUR
                license_svc.status(now=clock)
            license_svc.status(now=max_seen() + timedelta(hours=25))
            clock = M - timedelta(hours=23)
            st = license_svc.status(now=clock)
        moved = max_seen() - M
        check('2.14a anchor loop for 10 real days: the trusted date moved at least 9 days',
              moved >= timedelta(days=9), f'real {real - M}, trusted moved {moved}')
        check('2.14a2 ...flagged, and the stage is what the trusted date says (no longer warning)',
              st0['stage'] == 'warning' and st['clock_behind'] is True
              and st['stage'] == stage_at(max_seen(), paid214) and st['stage'] != 'warning',
              f'{st0["stage"]} -> {st}')

        # 2.14b crawl: hourly checks, the clock set back 23 h once a day.
        setup_214(paid214)
        clock = M
        for _ in range(10):
            for _ in range(24):
                clock += HOUR
                license_svc.status(now=clock)
            clock -= timedelta(hours=23)
        st = license_svc.status(now=clock)
        moved = max_seen() - M
        check('2.14b crawl for 10 real days: the trusted date moved at least 9 days',
              moved >= timedelta(days=9), f'trusted moved {moved}')
        check('2.14b2 ...flagged, and the stage follows the trusted date',
              st['clock_behind'] is True and st['stage'] == stage_at(max_seen(), paid214)
              and st['stage'] != 'warning', st)

        # 2.14c paying bar: correct clock, +75 years for 10 h, clock fixed.
        paid_ok = D6 + timedelta(days=200)
        setup_214(paid_ok)
        real = M + timedelta(hours=48)
        walk(M, real, step=HOUR)
        jumped = real + timedelta(days=365 * 75)
        for _ in range(10):
            jumped += HOUR
            real += HOUR
            license_svc.status(now=jumped)
        real += HOUR
        st = license_svc.status(now=real)
        check('2.14c paying bar: clock +75 years for 10 h, then fixed -> not flagged, ok',
              st['clock_behind'] is False and st['stage'] == 'ok', st)
        st = walk(real, real + timedelta(hours=100), step=HOUR)
        real += timedelta(hours=100)
        ahead = max_seen() - real
        check('2.14c2 ...100 h later still not flagged; max_seen_at at most 11 h ahead of real time',
              st['clock_behind'] is False and st['stage'] == 'ok'
              and timedelta(0) <= ahead <= timedelta(hours=11), f'ahead {ahead} {st}')

        # 2.14d PC off 3 days, clock correct.
        setup_214(paid_ok)
        real = M + timedelta(days=3)
        st = license_svc.status(now=real)
        check('2.14d PC off 3 days -> not flagged, stage from real time',
              st['clock_behind'] is False and st['stage'] == stage_at(real, paid_ok) == 'ok', st)
        st = walk(real, real + timedelta(hours=100), step=HOUR)
        real += timedelta(hours=100)
        check('2.14d2 ...100 h of checks later: not flagged, max_seen_at = real time',
              st['clock_behind'] is False and max_seen() == real,
              f"{setting('license.max_seen_at')} {st}")

        # 2.14e forgiveness keeps the time the jumped clock ran.
        setup_214(paid_ok)
        J6 = M + timedelta(days=365 * 75)
        walk(J6 - HOUR, J6 + timedelta(hours=30), step=HOUR)   # the jumped clock ran 30 h
        jf = license_svc._parse_ts(setting('license.jump_from'))
        jt = license_svc._parse_ts(setting('license.jump_to'))
        stored = max_seen()
        now_e = M + timedelta(hours=2)       # clock set back near the time before the jump
        license_svc.status(now=now_e)
        check('2.14e after forgiveness max_seen_at = max(now, jump_from + (stored - jump_to)) exactly',
              jf == M and jt == J6 and max_seen() == max(now_e, jf + (stored - jt))
              and setting('license.jump_from') is None,
              f"jf {jf} jt {jt} stored {stored} -> {setting('license.max_seen_at')}")

        # 2.14f a second jump while the anchor is live does not move it.
        setup_214(paid_ok)
        license_svc.status(now=J6)
        before = (setting('license.jump_from'), setting('license.jump_to'))
        license_svc.status(now=J6 + timedelta(hours=25))     # jumps again by more than 24 h
        after = (setting('license.jump_from'), setting('license.jump_to'))
        license_svc.status(now=J6 + timedelta(hours=26))
        later = (setting('license.jump_from'), setting('license.jump_to'))
        check('2.14f a second jump while an anchor is live leaves jump_from/jump_to unchanged',
              before == (zulu(M), zulu(J6)) and after == before and later == before,
              f'{before} {after} {later}')

        # 2.14g a clock reset far back (dead BIOS battery), then fixed: the fix is
        # not counted as elapsed time, so a paying bar is not pushed ahead.
        setup_214(paid_ok)
        real = M + timedelta(hours=10)
        walk(M, real, step=HOUR)
        st_back = license_svc.status(now=datetime(2000, 1, 1, tzinfo=UTC))
        real += timedelta(minutes=5)
        st = license_svc.status(now=real)
        check('2.14g clock reset to 2000 then fixed -> flagged while wrong; after the fix not flagged, ok',
              st_back['clock_behind'] is True and st['clock_behind'] is False and st['stage'] == 'ok'
              and max_seen() == real, f"{setting('license.max_seen_at')} {st}")

        # ── 2.7 CLI ─────────────────────────────────────────────────────────
        reset_license_state()
        runner = app.test_cli_runner()
        r = runner.invoke(args=['license-info', '--install-id'])
        check('2.7a license-info --install-id prints only the id',
              r.exit_code == 0 and r.output.strip() == IID, repr(r.output))
        r = runner.invoke(args=['license-info'])
        try:
            info = json.loads(r.output)
        except ValueError:
            info = {}
        check('2.7b license-info prints the status JSON',
              r.exit_code == 0 and info.get('install_id') == IID and info.get('stage') == 'activation'
              and set(info) >= {'stage', 'days_left', 'bar_name', 'paid_until', 'license_id',
                                'install_id', 'clock_behind', 'perpetual'}, r.output)
        cli_issued = datetime.now(UTC) - timedelta(minutes=1)
        cli_code = make_code(IID, None, cli_issued, license_id='lic-27')
        r = runner.invoke(args=['license-apply', cli_code])
        try:
            applied = json.loads(r.output)
        except ValueError:
            applied = {}
        check('2.7c license-apply good code -> exit 0 + status JSON',
              r.exit_code == 0 and applied.get('license_id') == 'lic-27' and applied.get('stage') == 'ok',
              f'{r.exit_code} {r.output!r}')

        def last_line(out):
            lines = [ln for ln in out.splitlines() if ln.strip()]
            return lines[-1] if lines else ''
        r = runner.invoke(args=['license-apply', 'no-es-un-codigo'])
        check('2.7d license-apply garbage -> exit 1, LICENSE_INVALID',
              r.exit_code == 1 and last_line(r.output) == 'LICENSE_INVALID', f'{r.exit_code} {r.output!r}')
        r = runner.invoke(args=['license-apply', make_code(str(uuid.uuid4()), None, datetime.now(UTC))])
        check('2.7e license-apply other install -> exit 1, LICENSE_OTHER_INSTALL',
              r.exit_code == 1 and last_line(r.output) == 'LICENSE_OTHER_INSTALL', f'{r.exit_code} {r.output!r}')
        r = runner.invoke(args=['license-apply', cli_code])
        try:
            again = json.loads(r.output)
        except ValueError:
            again = {}
        check('2.7f license-apply the same code again -> exit 0 + status JSON',
              r.exit_code == 0 and again.get('license_id') == 'lic-27', f'{r.exit_code} {r.output!r}')
        r = runner.invoke(args=['license-apply', make_code(IID, None, cli_issued, license_id='lic-27b')])
        check('2.7g license-apply other code, same issued_at -> exit 1, LICENSE_OLDER',
              r.exit_code == 1 and last_line(r.output) == 'LICENSE_OLDER', f'{r.exit_code} {r.output!r}')
        env = dict(os.environ, FLASK_APP='wsgi.py')
        p = subprocess.run(['flask', 'license-info', '--install-id'], cwd=str(Path(__file__).resolve().parents[1]),
                           env=env, capture_output=True, text=True, timeout=120)
        check('2.7h real `flask license-info --install-id`: stdout is exactly the id',
              p.returncode == 0 and p.stdout.strip() == IID, f'{p.returncode} {p.stdout!r} {p.stderr[-300:]!r}')

        # ── 2.8 cache ───────────────────────────────────────────────────────
        license_svc.clear_cache()
        st = license_svc.status()
        check('2.8a status() with the real clock: perpetual ok', st['stage'] == 'ok' and st['perpetual'], st)
        db.session.execute(text("DELETE FROM settings WHERE key = 'license.code'"))
        db.session.commit()
        st = license_svc.status()
        check('2.8b status() is cached (row deleted, still ok)', st['stage'] == 'ok', st)
        license_svc.clear_cache()
        st = license_svc.status()
        check('2.8c after the cache is cleared: activation', st['stage'] == 'activation'
              and setting('license.first_unlicensed_at') is not None, st)
        license_svc.apply(make_code(IID, None, datetime.now(UTC), license_id='lic-28'))
        st = license_svc.status()
        check('2.8d apply() clears the cache: recovery is immediate',
              st['stage'] == 'ok' and st['license_id'] == 'lic-28', st)
        check('2.8e a successful apply() deletes first_unlicensed_at',
              setting('license.first_unlicensed_at') is None, setting('license.first_unlicensed_at'))

        # ── 2.9 unreadable stored code counts as NO license ─────────────────
        db.session.execute(text("UPDATE settings SET value = 'BPL1.roto.roto' WHERE key = 'license.code'"))
        db.session.commit()
        license_svc._last_good = None       # as after a restart
        license_svc.clear_cache()
        F = (real_now + timedelta(days=100)).astimezone(TZ).date()
        try:
            st = license_svc.status(now=at(F, 12))
            raised = None
        except Exception as exc:  # noqa: BLE001
            st, raised = {}, exc
        check('2.9a garbage license.code: status() does not raise', raised is None, repr(raised))
        check('2.9b ...counts as no license: activation 14 days, license_unreadable, not an error',
              st.get('stage') == 'activation' and st.get('days_left') == 14 and st.get('license_unreadable') is True
              and st.get('error') is False and st.get('license_id') is None, st)
        check('2.9c ...first_unlicensed_at recorded (it was missing)',
              setting('license.first_unlicensed_at') == F.isoformat(), setting('license.first_unlicensed_at'))
        st = license_svc.status(now=at(F + timedelta(days=5), 12))
        check('2.9d first_unlicensed + 5 days -> activation', st['stage'] == 'activation' and st['days_left'] == 9, st)
        st = license_svc.status(now=at(F + timedelta(days=20), 12))
        check('2.9e first_unlicensed + 20 days -> read_only', st['stage'] == 'read_only', st)
        st = license_svc.status(now=at(F + timedelta(days=400), 12))
        check('2.9f first_unlicensed + 400 days -> locked', st['stage'] == 'locked' and st['license_unreadable'], st)
        db.session.execute(text("UPDATE settings SET value = :c WHERE key = 'license.code'"),
                           {'c': make_code(str(uuid.uuid4()), None, at(F, 1))})
        db.session.commit()
        st = license_svc.status(now=at(F + timedelta(days=401), 12))
        check('2.9g a valid perpetual code for ANOTHER install stored directly -> no license (locked)',
              st['stage'] == 'locked' and st['license_unreadable'] is True and st['perpetual'] is False, st)
        license_svc.clear_cache()
        r = app.test_cli_runner().invoke(args=['license-info'])
        check('2.9h license-info shows license_unreadable',
              r.exit_code == 0 and json.loads(r.output).get('license_unreadable') is True, r.output)

        # ── 2.10 unexpected errors never raise into callers ─────────────────
        def boom(conn):
            raise RuntimeError('simulated database failure')
        st = license_svc.apply(make_code(IID, None, at(F + timedelta(days=402), 11), license_id='lic-210'),
                               now=at(F + timedelta(days=402), 12))
        check('2.10a a good code replaces the unreadable one', st['stage'] == 'ok'
              and st['license_unreadable'] is False and st['license_id'] == 'lic-210', st)
        license_svc._latest_activity = boom
        try:
            st = license_svc.status(now=at(F + timedelta(days=402), 13))
            raised = None
        except Exception as exc:  # noqa: BLE001
            st, raised = {}, exc
        check('2.10b database failure: status() does not raise', raised is None, repr(raised))
        check('2.10c ...returns the last good result with error flag',
              st.get('stage') == 'ok' and st.get('error') is True and st.get('license_id') == 'lic-210', st)
        license_svc._last_good = None
        st = license_svc.status(now=at(F + timedelta(days=402), 14))
        check('2.10d no good result known: permissive activation with error flag and install id',
              st.get('stage') == 'activation' and st.get('error') is True and st.get('days_left') is None
              and st.get('install_id') == IID, st)
        license_svc.clear_cache()
        r = app.test_cli_runner().invoke(args=['license-info'])
        check('2.10e license-info still prints JSON on a database failure',
              r.exit_code == 0 and json.loads(r.output).get('error') is True, r.output)
        license_svc._latest_activity = ORIG_LATEST

        # ── 2.11 the caller's db.session is never touched ───────────────────
        db.session.rollback()
        db.session.close()
        license_svc.clear_cache()
        license_svc.status(now=at(F + timedelta(days=403), 9))
        check('2.11a status() does not open a transaction on the caller session',
              not db.session().in_transaction())
        db.session.add(Setting(key=PENDING_KEY, value='keep me'))
        db.session.flush()
        license_svc.status(now=at(F + timedelta(days=403), 10))
        license_svc.apply(make_code(IID, None, at(F + timedelta(days=403), 10), license_id='lic-211'),
                          now=at(F + timedelta(days=403), 11))
        license_svc._latest_activity = boom
        license_svc.status(now=at(F + timedelta(days=403), 12))      # the error path too
        license_svc._latest_activity = ORIG_LATEST
        seen_in_txn = scalar('SELECT value FROM settings WHERE key = :k', k=PENDING_KEY)
        db.session.commit()
        check('2.11b a pending caller write survives status(), apply() and the error path',
              seen_in_txn == 'keep me' and setting(PENDING_KEY) == 'keep me',
              f'{seen_in_txn!r} {setting(PENDING_KEY)!r}')
    finally:
        license_svc._latest_activity = ORIG_LATEST
        reset_license_state()
        db.session.execute(text('DELETE FROM settings WHERE key = :k'), {'k': PENDING_KEY})
        db.session.commit()
        if foreign_open:
            db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)"),
                               {'ids': foreign_open})
            db.session.commit()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
