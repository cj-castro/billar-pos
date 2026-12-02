"""License API and enforcement hook (Task 3): /api/v1/license, export, 403s.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Safe to run twice on the same database: it removes its own license.*
settings first and at the end. Run (inside the backend image, with
`cryptography` installed):

    FLASK_APP=wsgi.py python -m tests.test_license_api

The hook reads license_svc.status() with the REAL clock (cached 60 s), so the
stages are reached by writing license.first_unlicensed_at relative to today
and clearing the cache:
    activation  no first_unlicensed_at (recorded as today)
    read_only   first_unlicensed_at = today - 20 days  (read-only since 6 days)
    locked      first_unlicensed_at = today - 60 days  (locked since 16 days)
Both boundaries are days in the past, so an open drawer holds nothing.
"""
import csv
import io
import json
import os
import sys
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import license_core as lc  # noqa: E402
from app.services import license_key  # noqa: E402

VECTORS = json.loads((Path(__file__).parent / 'fixtures' / 'license_test_vectors.json').read_text())
PRIV, PUB = VECTORS['test_private_key_b64'], VECTORS['test_public_key_b64']
UTC = timezone.utc
API = '/api/v1'

RO_ES = 'La licencia está vencida: no se puede abrir la caja ni nuevas cuentas. Habla con el dueño.'
RO_EN = "The license has expired: the drawer and new tickets can't be opened. Talk to the owner."
LK_ES = 'Licencia vencida. El sistema está bloqueado hasta renovar la licencia.'
LK_EN = 'License expired. The system is locked until the license is renewed.'
PASTE_ES = {
    'LICENSE_INVALID': 'El código no es válido. Revisa que lo copiaste completo.',
    'LICENSE_OTHER_INSTALL': 'Este código es para otra instalación.',
    'LICENSE_OLDER': 'Este código es más antiguo que la licencia actual.',
}

passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def zulu(dt):
    return dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def make_code(install, paid_until, issued_at, license_id=None):
    return lc.sign({
        'v': 1,
        'license_id': license_id or f'lic-{uuid.uuid4()}',
        'bar_id': 'bar-test',
        'bar_name': 'Bar de Prueba API',
        'install_id': install,
        'plan': 'standard',
        'issued_at': zulu(issued_at),
        'paid_until': paid_until.isoformat() if paid_until else None,
        'grace_days': 14,
        'readonly_days': 30,
    }, PRIV)


def refused(r, code):
    """True if r is the hook's 403 with this code and both languages."""
    j = r.get_json(silent=True) or {}
    es, en = (RO_ES, RO_EN) if code == 'LICENSE_READ_ONLY' else (LK_ES, LK_EN)
    return (r.status_code == 403 and j.get('error') == code and j.get('message') == es
            and j.get('message_es') == es and j.get('message_en') == en)


def not_license(r):
    """The hook let the request through (whatever the view then answered)."""
    j = r.get_json(silent=True) or {}
    return j.get('error') not in ('LICENSE_READ_ONLY', 'LICENSE_LOCKED')


def brief(r):
    return f'{r.status_code} {(r.get_data(as_text=True) or "")[:200]}'


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

license_key.PUBLIC_KEYS = [PUB]   # the service reads this at call time

with app.app_context():
    from app.services import license_svc, venue_svc

    TZ = venue_svc.bar_tz()

    def today():
        return datetime.now(TZ).date()

    def scalar(sql, **kw):
        db.session.rollback()
        return db.session.execute(text(sql), kw).scalar()

    def execute(sql, **kw):
        db.session.rollback()
        db.session.execute(text(sql), kw)
        db.session.commit()

    def reset_license_state():
        execute("DELETE FROM settings WHERE key IN "
                "('license.code', 'license.first_unlicensed_at', 'license.max_seen_at')")
        license_svc.clear_cache()

    def unlicensed_since(days_ago):
        reset_license_state()
        execute("INSERT INTO settings (key, value) VALUES ('license.first_unlicensed_at', :v)",
                v=(today() - timedelta(days=days_ago)).isoformat())
        license_svc.clear_cache()

    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()
    wtr = User.query.filter_by(role='WAITER', is_active=True).first()

    def tok(u, role):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': role, 'name': u.name})}
    HA, HM, HW = tok(adm, 'ADMIN'), tok(mgr, 'MANAGER'), tok(wtr, 'WAITER')

    IID = license_svc.install_id()

    # Other suite tests may leave a drawer OPEN, or counting by denomination on.
    # Put both aside for this test and back at the end.
    reset_license_state()
    foreign_open = [r[0] for r in db.session.execute(text(
        "SELECT id FROM cash_sessions WHERE status = 'OPEN'")).fetchall()]
    if foreign_open:
        execute("UPDATE cash_sessions SET status = 'CLOSED' WHERE id = ANY(:ids)", ids=foreign_open)
    saved_count_flag = scalar("SELECT value FROM settings WHERE key = 'cash.count_by_denomination'")
    execute("INSERT INTO settings (key, value) VALUES ('cash.count_by_denomination', 'off') "
            "ON CONFLICT (key) DO UPDATE SET value = 'off'")
    my_session = None
    real_status = license_svc.status

    try:
        # ── 3.1 GET shape ───────────────────────────────────────────────────
        r = client.get(f'{API}/license', headers=HA)
        ja = r.get_json() or {}
        check('3.1a ADMIN GET /license -> 200, activation on a fresh install',
              r.status_code == 200 and ja.get('stage') == 'activation', brief(r))
        check('3.1b ADMIN sees stage, days_left, bar_name, clock_behind, perpetual + install_id, paid_until, license_id',
              {'stage', 'days_left', 'bar_name', 'clock_behind', 'perpetual',
               'install_id', 'paid_until', 'license_id'} <= set(ja) and ja.get('install_id') == IID,
              sorted(ja))
        r = client.get(f'{API}/license', headers=HW)
        jw = r.get_json() or {}
        check('3.1c WAITER GET /license -> 200 with exactly the public fields',
              r.status_code == 200 and set(jw) == {'stage', 'days_left', 'bar_name', 'clock_behind', 'perpetual'},
              f'{r.status_code} {sorted(jw)}')
        r = client.get(f'{API}/license')
        check('3.1d GET /license without a token -> 401', r.status_code == 401, brief(r))

        # ── 3.2 POST good / bad codes, audit ────────────────────────────────
        now = datetime.now(UTC)
        lic_a = f'lic-{uuid.uuid4()}'
        good = make_code(IID, today() + timedelta(days=100), now - timedelta(hours=2), lic_a)
        audits_before = scalar("SELECT count(*) FROM audit_log WHERE action = 'LICENSE_APPLIED'")
        r = client.post(f'{API}/license', headers=HA, json={'code': '  ' + good + '\n'})
        j = r.get_json() or {}
        check('3.2a ADMIN POST a good code (with stray spaces) -> 200, stage ok, license id',
              r.status_code == 200 and j.get('stage') == 'ok' and j.get('license_id') == lic_a
              and j.get('install_id') == IID, brief(r))
        row = db.session.execute(text(
            "SELECT user_id, after_state FROM audit_log WHERE action = 'LICENSE_APPLIED' "
            "ORDER BY id DESC LIMIT 1")).fetchone()
        check('3.2b one LICENSE_APPLIED audit row, by the admin, naming the license',
              scalar("SELECT count(*) FROM audit_log WHERE action = 'LICENSE_APPLIED'") == audits_before + 1
              and row is not None and row[0] == adm.id and (row[1] or {}).get('license_id') == lic_a,
              f'{row}')

        def post_err(body, headers=HA):
            r = client.post(f'{API}/license', headers=headers, json=body)
            j = r.get_json(silent=True) or {}
            return r, j

        r, j = post_err({'code': 'BPL1.garbage.text'})
        check('3.2c a bad code -> 422 LICENSE_INVALID with the Spanish and English message',
              r.status_code == 422 and j.get('error') == 'LICENSE_INVALID'
              and j.get('message') == PASTE_ES['LICENSE_INVALID'] and bool(j.get('message_en')), brief(r))
        r, j = post_err({})
        check('3.2d no code -> 422 LICENSE_INVALID', r.status_code == 422 and j.get('error') == 'LICENSE_INVALID',
              brief(r))
        r, j = post_err({'code': 12345})
        check('3.2e a code that is not text -> 422 LICENSE_INVALID',
              r.status_code == 422 and j.get('error') == 'LICENSE_INVALID', brief(r))
        r, j = post_err({'code': make_code(str(uuid.uuid4()), today() + timedelta(days=100), now)})
        check('3.2f a code for another install -> 422 LICENSE_OTHER_INSTALL',
              r.status_code == 422 and j.get('error') == 'LICENSE_OTHER_INSTALL'
              and j.get('message') == PASTE_ES['LICENSE_OTHER_INSTALL'], brief(r))
        r, j = post_err({'code': make_code(IID, today() + timedelta(days=400), now - timedelta(days=3))})
        check('3.2g an older code -> 422 LICENSE_OLDER',
              r.status_code == 422 and j.get('error') == 'LICENSE_OLDER'
              and j.get('message') == PASTE_ES['LICENSE_OLDER'], brief(r))
        r, j = post_err({'code': good})
        check('3.2h re-pasting the stored code -> 200', r.status_code == 200 and j.get('license_id') == lic_a,
              brief(r))
        r, j = post_err({'code': good}, headers=HW)
        check('3.2i WAITER POST /license -> 403', r.status_code == 403, brief(r))
        r, j = post_err({'code': good}, headers=HM)
        check('3.2j MANAGER POST /license -> 403', r.status_code == 403, brief(r))
        check('3.2k refused pastes wrote no LICENSE_APPLIED row',
              scalar("SELECT count(*) FROM audit_log WHERE action = 'LICENSE_APPLIED'") == audits_before + 2)

        # ── 3.3 read_only ───────────────────────────────────────────────────
        reset_license_state()
        r = client.post(f'{API}/cash/open', headers=HM, json={'opening_fund_cents': 0})
        my_session = (r.get_json() or {}).get('id')
        check('3.3a (setup) activation: the drawer opens', r.status_code == 201, brief(r))
        r = client.post(f'{API}/tickets', headers=HW, json={'ticket_type': 'EXPRESS', 'customer_name': 'Lic A'})
        tid = (r.get_json() or {}).get('id')
        check('3.3b (setup) activation: a ticket opens', r.status_code == 201 and tid, brief(r))
        r = client.post(f'{API}/tickets', headers=HW, json={'ticket_type': 'EXPRESS', 'customer_name': 'Lic B'})
        tid_b = (r.get_json() or {}).get('id')
        r = client.post(f'{API}/waiting-list', headers=HW, json={'party_name': 'Lic fila'})
        entry = (r.get_json() or {}).get('id')
        r = client.post(f'{API}/waiting-list', headers=HW, json={'party_name': 'Lic sentada', 'floor_ticket_id': tid_b})
        seated = (r.get_json() or {}).get('id')
        check('3.3c (setup) a second ticket, a waiting party and a party seated on that ticket',
              bool(tid_b and entry and seated), brief(r))
        menu = scalar("SELECT id FROM menu_items WHERE is_active AND price_cents > 0 "
                      "AND NOT EXISTS (SELECT 1 FROM menu_item_modifier_groups g WHERE g.menu_item_id = menu_items.id) "
                      "ORDER BY name LIMIT 1")

        unlicensed_since(20)
        r = client.get(f'{API}/license', headers=HA)
        check('3.3d stage is read_only', (r.get_json() or {}).get('stage') == 'read_only', brief(r))
        r = client.post(f'{API}/cash/open', headers=HM, json={'opening_fund_cents': 0})
        check('3.3e read_only: POST /cash/open -> 403 LICENSE_READ_ONLY (es/en)',
              refused(r, 'LICENSE_READ_ONLY'), brief(r))
        r = client.post(f'{API}/tickets', headers=HW, json={'ticket_type': 'EXPRESS'})
        check('3.3f read_only: POST /tickets -> 403 LICENSE_READ_ONLY', refused(r, 'LICENSE_READ_ONLY'), brief(r))
        r = client.post(f'{API}/tickets/staff', headers=HM, json={'pin': '0000'})
        check('3.3g read_only: POST /tickets/staff -> 403 LICENSE_READ_ONLY', refused(r, 'LICENSE_READ_ONLY'),
              brief(r))
        r = client.post(f'{API}/tickets/{tid}/move-items', headers=HW,
                        json={'items': [], 'new_account_name': 'Cuenta nueva'})
        check('3.3h read_only: move-items to a NEW account -> 403 LICENSE_READ_ONLY',
              refused(r, 'LICENSE_READ_ONLY'), brief(r))
        r = client.post(f'{API}/tickets/{tid}/move-items', headers=HW,
                        json={'items': [], 'target_ticket_id': tid_b})
        check('3.3i read_only: move-items to an existing ticket passes the hook', not_license(r), brief(r))
        res = scalar("SELECT id FROM resources WHERE is_active AND status = 'AVAILABLE' ORDER BY code LIMIT 1")
        r = client.post(f'{API}/waiting-list/{entry}/assign', headers=HW, json={'resource_id': res})
        check('3.3j read_only: seating a waiting party with no tab -> 403 LICENSE_READ_ONLY',
              refused(r, 'LICENSE_READ_ONLY'), brief(r))
        r = client.post(f'{API}/waiting-list/{seated}/assign', headers=HW, json={})
        check('3.3j2 read_only: seating a party that already has an open tab passes the hook (view answers 400)',
              r.status_code == 400 and not_license(r), brief(r))
        r = client.get(f'{API}/resources', headers=HW)
        check('3.3k read_only: GET /resources -> 200', r.status_code == 200, brief(r))
        r = client.post(f'{API}/tickets/{tid}/items', headers=HW, json={'menu_item_id': menu, 'quantity': 1})
        check('3.3l read_only: adding an item to an open ticket -> 201', r.status_code == 201, brief(r))
        client.post(f'{API}/tickets/{tid}/send-order', headers=HW)
        total = scalar('SELECT total_cents FROM tickets WHERE id = :t', t=tid) or 0
        r = client.post(f'{API}/tickets/{tid}/close', headers=HW,
                        json={'payment_type': 'CASH', 'tendered_cents': total, 'tip_cents': 0})
        check('3.3m read_only: closing the ticket -> 200', r.status_code == 200, brief(r))
        r = client.post(f'{API}/tickets/{tid_b}/close', headers=HW,
                        json={'payment_type': 'CASH', 'tendered_cents': 0, 'tip_cents': 0})
        check('3.3n read_only: closing the empty ticket -> 200', r.status_code == 200, brief(r))
        execute("UPDATE waiting_list SET status = 'CANCELLED' WHERE id IN (:e, :s) "
                "AND status IN ('WAITING', 'SEATED')", e=entry, s=seated)
        r = client.post(f'{API}/cash/close', headers=HM, json={'closing_cash_counted_cents': total})
        check('3.3o read_only: closing the drawer -> 200', r.status_code == 200, brief(r))
        if r.status_code == 200:
            my_session = None

        # ── 3.4 locked ──────────────────────────────────────────────────────
        unlicensed_since(60)
        r = client.get(f'{API}/license', headers=HW)
        check('3.4a stage is locked; GET /license still answers', r.status_code == 200
              and (r.get_json() or {}).get('stage') == 'locked', brief(r))
        r = client.get(f'{API}/resources', headers=HW)
        check('3.4b locked: GET /resources -> 403 LICENSE_LOCKED (es/en)', refused(r, 'LICENSE_LOCKED'), brief(r))
        r = client.get(f'{API}/reports/sales', headers=HA)
        check('3.4c locked: reports -> 403 LICENSE_LOCKED', refused(r, 'LICENSE_LOCKED'), brief(r))
        r = client.put(f'{API}/settings/kds_sound_enabled', headers=HA, json={'value': 'true'})
        check('3.4d locked: PUT /settings -> 403 LICENSE_LOCKED', refused(r, 'LICENSE_LOCKED'), brief(r))
        r = client.get(f'{API}/health')
        check('3.4e locked: GET /health -> 200', r.status_code == 200 and (r.get_json() or {}).get('status') == 'ok',
              brief(r))
        r = client.get(f'{API}/analytics/health', headers=HA)
        check('3.4f locked: GET /analytics/health passes the hook', not_license(r), brief(r))
        r = client.post(f'{API}/auth/login', json={'username': 'admin', 'password': 'not-the-password'})
        check('3.4g locked: POST /auth/login passes the hook (401 for a wrong password)',
              r.status_code == 401 and not_license(r), brief(r))
        r = client.get(f'{API}/auth/me', headers=HW)
        check('3.4h locked: GET /auth/me -> 200', r.status_code == 200, brief(r))
        r = client.get(f'{API}/venue')
        check('3.4i locked: GET /venue -> 200', r.status_code == 200, brief(r))
        r = client.get(f'{API}/license/export', headers=HA)
        check('3.4j locked: the export still works', r.status_code == 200, f'{r.status_code}')
        r = client.open(f'{API}/tickets', method='OPTIONS')
        check('3.4k locked: OPTIONS passes the hook', not_license(r), brief(r))
        r = client.get('/')
        check('3.4l locked: a non-/api/ path passes the hook', not_license(r), brief(r))

        # ── 3.5 a newer license unlocks within one request ──────────────────
        lic_b = f'lic-{uuid.uuid4()}'
        r = client.post(f'{API}/license', headers=HA,
                        json={'code': make_code(IID, today() + timedelta(days=200), datetime.now(UTC), lic_b)})
        check('3.5a locked: ADMIN POST /license with a new code -> 200, stage ok',
              r.status_code == 200 and (r.get_json() or {}).get('stage') == 'ok', brief(r))
        r = client.get(f'{API}/resources', headers=HW)
        check('3.5b the very next request is allowed (no restart, no wait)', r.status_code == 200, brief(r))

        # ── 3.6 settings PUT refuses license.* ──────────────────────────────
        stored_code = scalar("SELECT value FROM settings WHERE key = 'license.code'")
        for key in ('license.code', 'license.max_seen_at', 'license.first_unlicensed_at', 'license.install_id'):
            for name, h in (('ADMIN', HA), ('MANAGER', HM), ('WAITER', HW)):
                r = client.put(f'{API}/settings/{key}', headers=h, json={'value': 'x'})
                j = r.get_json(silent=True) or {}
                check(f'3.6 PUT /settings/{key} as {name} -> 403 FORBIDDEN',
                      r.status_code == 403 and j.get('error') == 'FORBIDDEN' and bool(j.get('message')), brief(r))
        r = client.patch(f'{API}/settings/license.code', headers=HA, json={'value': 'x'})
        check('3.6 PATCH /settings/license.code as ADMIN -> 403', r.status_code == 403, brief(r))
        check('3.6 the stored license code is unchanged',
              scalar("SELECT value FROM settings WHERE key = 'license.code'") == stored_code
              and scalar("SELECT value FROM settings WHERE key = 'license.install_id'") == IID)

        # ── 3.7 export ──────────────────────────────────────────────────────
        exports_before = scalar("SELECT count(*) FROM audit_log WHERE action = 'LICENSE_DATA_EXPORT'")
        r = client.get(f'{API}/license/export', headers=HA)
        disp = r.headers.get('Content-Disposition', '')
        check('3.7a ADMIN export -> 200 application/zip, named licencia-datos-<date>.zip',
              r.status_code == 200 and r.mimetype == 'application/zip'
              and f'licencia-datos-{today().isoformat()}.zip' in disp, f'{r.status_code} {r.mimetype} {disp}')
        try:
            zf = zipfile.ZipFile(io.BytesIO(r.get_data()))
            names = set(zf.namelist())
        except zipfile.BadZipFile:
            zf, names = None, set()
        tables = {t for (t,) in db.session.execute(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")).fetchall()}
        check('3.7b one <table>.csv per base table, schema_migrations left out',
              names == {f'{t}.csv' for t in tables if t != 'schema_migrations'} and 'tickets.csv' in names
              and 'settings.csv' in names and 'schema_migrations.csv' not in names,
              f'{len(names)} files, {len(tables)} tables; missing {sorted({f"{t}.csv" for t in tables} - names)[:5]}')
        if zf is not None and 'tickets.csv' in names:
            rows = list(csv.reader(io.TextIOWrapper(zf.open('tickets.csv'), encoding='utf-8')))
            check('3.7c tickets.csv has a header and every ticket',
                  rows and 'id' in rows[0] and len(rows) - 1 == scalar('SELECT count(*) FROM tickets'),
                  f'{len(rows) - 1} rows')
            srows = list(csv.DictReader(io.TextIOWrapper(zf.open('settings.csv'), encoding='utf-8')))
            check('3.7d settings.csv holds the settings (license.install_id included)',
                  any(s.get('key') == 'license.install_id' and s.get('value') == IID for s in srows))
        else:
            check('3.7c tickets.csv has a header and every ticket', False, 'no zip')
            check('3.7d settings.csv holds the settings', False, 'no zip')
        check('3.7e the export is audited (LICENSE_DATA_EXPORT)',
              scalar("SELECT count(*) FROM audit_log WHERE action = 'LICENSE_DATA_EXPORT'") == exports_before + 1)
        r = client.get(f'{API}/license/export', headers=HW)
        check('3.7f WAITER export -> 403', r.status_code == 403, brief(r))
        r = client.get(f'{API}/license/export', headers=HM)
        check('3.7g MANAGER export -> 403', r.status_code == 403, brief(r))

        # ── 3.8 unreadable stored dates (ruling 2) ──────────────────────────
        reset_license_state()
        execute("INSERT INTO settings (key, value) VALUES ('license.max_seen_at', '9999-12-31T23:59:59-12:00')")
        license_svc.clear_cache()
        license_svc._last_good = None
        st = license_svc.status()
        check('3.8a max_seen_at past year 9999 (OverflowError) is ignored: no error, activation 14 days',
              st.get('error') is False and st.get('stage') == 'activation' and st.get('days_left') == 14, st)
        seen = scalar("SELECT value FROM settings WHERE key = 'license.max_seen_at'") or ''
        check('3.8b ... and max_seen_at is re-recorded as a readable instant',
              seen.endswith('Z') and seen[:4] != '9999', seen)
        reset_license_state()
        execute("INSERT INTO settings (key, value) VALUES ('license.first_unlicensed_at', '2999-01-01')")
        license_svc.clear_cache()
        st = license_svc.status()
        check('3.8c first_unlicensed_at in the future counts as today (activation, 14 days)',
              st.get('error') is False and st.get('stage') == 'activation' and st.get('days_left') == 14, st)
        check('3.8d ... and is re-recorded as today',
              scalar("SELECT value FROM settings WHERE key = 'license.first_unlicensed_at'") == today().isoformat())
        reset_license_state()
        execute("INSERT INTO settings (key, value) VALUES "
                "('license.first_unlicensed_at', '9999-12-31T23:59:59-12:00')")
        license_svc.clear_cache()
        license_svc._last_good = None
        st = license_svc.status()
        check('3.8e first_unlicensed_at past year 9999 (OverflowError) restarts today, no error',
              st.get('error') is False and st.get('stage') == 'activation' and st.get('days_left') == 14, st)

        # ── 3.9 the hook never raises ───────────────────────────────────────
        def boom(*a, **kw):
            raise RuntimeError('simulated failure')
        license_svc.status = boom
        try:
            r = client.get(f'{API}/resources', headers=HW)
        finally:
            license_svc.status = real_status
        check('3.9 a failure inside the hook lets the request through', r.status_code == 200, brief(r))
    finally:
        license_svc.status = real_status
        reset_license_state()
        if my_session:
            execute("UPDATE cash_sessions SET status = 'CLOSED', closed_at = now() WHERE id = :s", s=my_session)
        if foreign_open:
            execute("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)", ids=foreign_open)
        if saved_count_flag is None:
            execute("DELETE FROM settings WHERE key = 'cash.count_by_denomination'")
        else:
            execute("UPDATE settings SET value = :v WHERE key = 'cash.count_by_denomination'", v=saved_count_flag)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
