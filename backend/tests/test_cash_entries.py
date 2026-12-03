"""Cash entries (cash put into the open drawer) -- against a SCRATCH database.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Expects migrations up to 061. Run:

    docker run --rm --entrypoint python --network billar-pos_billiardbar_net \\
        -v "$PWD:/repo" -w /repo/backend \\
        -e DATABASE_URL=postgresql://billiard:billiard_secret@postgres:5432/billar_scratch_x \\
        billar-pos-backend -m tests.test_cash_entries
"""
import os
import secrets
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.user import User  # noqa: E402

passed = failed = 0
MIGRATION = Path(__file__).resolve().parents[1] / 'migrations' / 'sql' / '061_cash_entries.sql'
BASE = '/api/v1/cash'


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


def run_migration():
    """The file has its own BEGIN/COMMIT, so run it on a raw connection."""
    conn = db.engine.raw_connection()
    try:
        conn.cursor().execute(MIGRATION.read_text())
        conn.commit()
    finally:
        conn.close()


def token(user, role):
    return {'Authorization': 'Bearer ' + create_access_token(
        identity=user.id, additional_claims={'role': role, 'name': user.name})}


def make_user(role, pin, active=True):
    u = User(username='ce_' + uuid.uuid4().hex[:10], name='CE ' + role, role=role, is_active=active)
    u.set_password(secrets.token_urlsafe(16))  # throwaway scratch-DB user
    u.set_pin(pin)
    db.session.add(u)
    db.session.commit()
    return u


def audits(action):
    return AuditLog.query.filter_by(action=action).order_by(AuditLog.id).all()


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    old_admin_pin = adm.pin_hash
    adm.set_pin('8462')
    db.session.commit()
    created_users = []
    inserted_session = None
    closed_sessions = []
    try:
        mgr = make_user('MANAGER', '5731')
        wtr = make_user('WAITER', '2468')
        ina = make_user('MANAGER', '9753', active=False)
        created_users = [mgr, wtr, ina]
        HA, HM, HW = token(adm, 'ADMIN'), token(mgr, 'MANAGER'), token(wtr, 'WAITER')

        if not scalar("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'"):
            inserted_session = str(uuid.uuid4())
            db.session.execute(text("""INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)
                VALUES (:i, CURRENT_DATE, 'OPEN', 0, :u, now())"""), {'i': inserted_session, 'u': adm.id})
            db.session.commit()

        # ===== Section 1: table, migration, the three endpoints ==============
        cons = {r[0] for r in db.session.execute(text(
            "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass('cash_entries')")).all()}
        idx = {r[0] for r in db.session.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'cash_entries'")).all()}
        want = {'ck_cash_entries_amount_positive', 'ck_cash_entries_source', 'ck_cash_entries_note_not_blank'}
        check('1.1 table cash_entries has the three named constraints and the index',
              want <= cons and 'ix_cash_entries_session_id' in idx, f'{sorted(cons)} {sorted(idx)}')

        try:
            run_migration()
            n = scalar("SELECT count(*) FROM schema_migrations WHERE version = '061'")
            check('1.2 running 061 again raises nothing; one 061 row', n == 1, f'rows={n}')
        except Exception as e:
            check('1.2 running 061 again raises nothing; one 061 row', False, repr(e))
        db.session.rollback()

        def post(body, h=HM):
            return client.post(f'{BASE}/current/entries', json=body, headers=h)

        good = {'amount_cents': 50000, 'source': 'SAFE', 'note': '  Reponer fondo ', 'pin': '5731'}
        r = post(good)
        j = r.get_json() or {}
        db.session.expire_all()
        check('1.3 manager POST -> 201, note trimmed, authorized_by = PIN user, one CASH_ENTRY_ADDED audit',
              r.status_code == 201 and j.get('note') == 'Reponer fondo' and j.get('authorized_by') == mgr.id
              and j.get('created_by') == mgr.id and len(audits('CASH_ENTRY_ADDED')) == 1,
              f'{r.status_code} {j}')
        entry_id = j.get('id')

        ok = True
        for bad in (0, -1, 100000001, '500', 5.5, True):
            r = post({**good, 'amount_cents': bad})
            jj = r.get_json() or {}
            want_msg = 'El monto es demasiado grande.' if bad == 100000001 else 'El monto debe ser mayor que $0.'
            if not (r.status_code == 422 and jj.get('field') == 'amount_cents' and jj.get('message') == want_msg):
                ok = False
                print('   amount', repr(bad), r.status_code, jj)
        check('1.4 amount_cents 0, -1, 100000001, "500", 5.5, True -> 422 field amount_cents; '
              'too large says "demasiado grande", the rest "mayor que $0"', ok)

        ok = True
        for body, field in (({**good, 'source': 'BANK'}, 'source'), ({**good, 'note': '   '}, 'note'),
                            ({**good, 'note': 'x' * 501}, 'note')):
            r = post(body)
            jj = r.get_json() or {}
            if not (r.status_code == 422 and jj.get('field') == field):
                ok = False
                print('   ', field, r.status_code, jj)
        check('1.5 source BANK -> 422 source; note blank / 501 chars -> 422 note', ok)

        before = scalar("SELECT count(*) FROM cash_entries")
        r = post({**good, 'pin': '0000'})
        db.session.expire_all()
        check('1.6 pin 0000 -> 401 INVALID_PIN, no entry, one CASH_ENTRY_BAD_PIN audit',
              r.status_code == 401 and (r.get_json() or {}).get('error') == 'INVALID_PIN'
              and scalar("SELECT count(*) FROM cash_entries") == before and len(audits('CASH_ENTRY_BAD_PIN')) == 1,
              f'{r.status_code}')

        def bad_pin_rows():
            return AuditLog.query.filter_by(action='CASH_ENTRY_BAD_PIN', user_id=mgr.id).count()
        n_entries, n_bad = scalar("SELECT count(*) FROM cash_entries"), bad_pin_rows()
        r1, r2 = post({**good, 'pin': '2468'}), post({**good, 'pin': '9753'})
        db.session.expire_all()
        n_entries2, n_bad2 = scalar("SELECT count(*) FROM cash_entries"), bad_pin_rows()
        check('1.7 waiter PIN and inactive manager PIN -> 401 each, no entry, two CASH_ENTRY_BAD_PIN rows',
              r1.status_code == 401 and r2.status_code == 401 and n_entries2 == n_entries
              and n_bad2 == n_bad + 2,
              f'{r1.status_code} {r2.status_code} entries {n_entries}->{n_entries2} bad_pin {n_bad}->{n_bad2}')

        r1 = post(good, HW)
        r2 = client.get(f'{BASE}/current/entries', headers=HW)
        check('1.8 waiter token POST and GET -> 403', r1.status_code == 403 and r2.status_code == 403,
              f'{r1.status_code} {r2.status_code}')

        cur = scalar("SELECT session_id FROM cash_entries WHERE id = :i", i=entry_id)
        old_id = str(uuid.uuid4())
        db.session.execute(text("""INSERT INTO cash_entries (id, session_id, amount_cents, source, note,
            created_by, authorized_by, created_at)
            VALUES (:i, :s, 100, 'OTHER', 'vieja', :u, :u, now() - interval '2 hours')"""),
            {'i': old_id, 's': cur, 'u': mgr.id})
        db.session.commit()
        r = client.get(f'{BASE}/current/entries', headers=HM)
        lst = r.get_json() or []
        order = [e['id'] for e in lst] if isinstance(lst, list) else []
        check('1.9 GET as manager -> newest first (older entry last), contains 1.3 entry',
              r.status_code == 200 and order[:1] == [entry_id] and old_id in order and order.index(old_id) > 0,
              f'{r.status_code} n={len(lst)}')
        db.session.execute(text("DELETE FROM cash_entries WHERE id = :i"), {'i': old_id})
        db.session.commit()

        r = client.delete(f'{BASE}/entries/{entry_id}', headers=HM)
        c1 = r.status_code
        db.session.expire_all()
        still = scalar("SELECT count(*) FROM cash_entries WHERE id = :i", i=entry_id)
        r = client.delete(f'{BASE}/entries/{entry_id}', headers=HA)
        c2 = r.status_code
        db.session.expire_all()
        gone = scalar("SELECT count(*) FROM cash_entries WHERE id = :i", i=entry_id) == 0
        da = audits('CASH_ENTRY_DELETED')
        before_ok = len(da) == 1 and (da[0].before_state or {}).get('id') == entry_id \
            and (da[0].before_state or {}).get('amount_cents') == 50000
        c3 = client.delete(f'{BASE}/entries/{entry_id}', headers=HA).status_code
        check('1.10 manager DELETE 403; admin DELETE 200, row gone, audit before == entry; again 404',
              c1 == 403 and still == 1 and c2 == 200 and gone and before_ok and c3 == 404,
              f'{c1} {still} {c2} {gone} {before_ok} {c3}')

        ids = [r[0] for r in db.session.execute(text("SELECT id FROM cash_sessions WHERE status = 'OPEN'")).all()]
        closed_sessions = ids
        db.session.execute(text("UPDATE cash_sessions SET status = 'CLOSED' WHERE status = 'OPEN'"))
        db.session.commit()
        r = post(good)
        check('1.11 no OPEN session -> 404 NO_OPEN_SESSION',
              r.status_code == 404 and (r.get_json() or {}).get('error') == 'NO_OPEN_SESSION', f'{r.status_code}')
        db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)"), {'ids': ids})
        db.session.commit()
        closed_sessions = []

        # 1.12 the session closes between the read and the lock: 404, no entry.
        import app.api.cash_session as cs  # noqa: E402
        real_current = cs._current_session
        n_before = scalar("SELECT count(*) FROM cash_entries")

        def racing_current():
            s = real_current()
            if s is not None:
                db.session.execute(text("UPDATE cash_sessions SET status = 'CLOSED' WHERE id = :i"), {'i': s.id})
                db.session.commit()
                closed_sessions.append(s.id)
            return s
        cs._current_session = racing_current
        try:
            r = post(good)
        finally:
            cs._current_session = real_current
        db.session.expire_all()
        check('1.12 session closed after the read, before the lock -> 404, no entry',
              r.status_code == 404 and (r.get_json() or {}).get('error') == 'NO_OPEN_SESSION'
              and scalar("SELECT count(*) FROM cash_entries") == n_before, f'{r.status_code}')
        db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)"), {'ids': closed_sessions})
        db.session.commit()
        closed_sessions = []

        # 1.13 the factory template empties every table that references
        # cash_sessions (058's tables and cash_entries), or its TRUNCATE fails.
        ft = (Path(__file__).resolve().parents[2] / 'scripts' / 'deploy' / 'factory_template.sql').read_text()
        trunc = ft.split('TRUNCATE TABLE', 1)[1].split('RESTART IDENTITY', 1)[0]
        trunc_names = {w.strip().rstrip(',') for w in trunc.split()}
        for t in ('cash_entries', 'cash_counts', 'cash_count_lines', 'cash_envelopes'):
            check(f'1.13 factory TRUNCATE list has {t}', t in trunc_names)

        # ===== Section 2: expected cash, summaries, email =====================
        # The test owns a fresh session; every other OPEN session is parked
        # CLOSED and restored in the finally block.
        parked = [r[0] for r in db.session.execute(text("SELECT id FROM cash_sessions WHERE status = 'OPEN'")).all()]
        closed_sessions = parked
        db.session.execute(text("UPDATE cash_sessions SET status = 'CLOSED' WHERE status = 'OPEN'"))
        db.session.commit()
        denom_row = db.session.execute(text(
            "SELECT value FROM settings WHERE key = 'cash.count_by_denomination'")).first()
        own = None
        try:
            r = client.post(f'{BASE}/open', json={'opening_fund_cents': 10000}, headers=HA)
            own = (r.get_json() or {}).get('id')
            check('2.0 fresh session opened for Section 2', r.status_code == 201 and own, f'{r.status_code} {r.get_json()}')

            # Analytics -> Caja reads v_bola8_flujo_caja. Rebuild it with the
            # installer the app uses (init-db STEP 26 / apply-migrations), so
            # the checks test this code's view, not whatever the DB holds.
            from app.analytics_views import ensure_analytics_views  # noqa: E402
            views_ok = ensure_analytics_views(db)
            check('2.0b analytics views installed', views_ok is True)

            def view_diff(sid):
                db.session.expire_all()
                return db.session.execute(text(
                    "SELECT diferencia_mxn FROM v_bola8_flujo_caja WHERE session_id = :s"), {'s': sid}).scalar()

            def summ(h=HA, sid=None):
                url = f'{BASE}/{sid}/summary' if sid else f'{BASE}/current/summary'
                rr = client.get(url, headers=h)
                return rr.status_code, (rr.get_json() or {}).get('summary', {})

            def add(amount, note):
                return client.post(f'{BASE}/current/entries', headers=HM,
                                   json={'amount_cents': amount, 'source': 'OWNER', 'note': note, 'pin': '5731'})

            c0, s0 = summ()
            e1, e2 = add(30000, 'uno'), add(1250, 'dos')
            c1, s1 = summ()
            id1 = (e1.get_json() or {}).get('id')
            ids2 = {id1, (e2.get_json() or {}).get('id')}
            check('2.1 admin summary: expected_cash rises by exactly 31250; cash_in_cents == 31250; cash_entries lists both',
                  c0 == c1 == 200 and s1.get('expected_cash_cents') == s0.get('expected_cash_cents') + 31250
                  and s0.get('cash_in_cents') == 0 and s1.get('cash_in_cents') == 31250
                  and {e['id'] for e in s1.get('cash_entries', [])} == ids2,
                  f"{s0.get('expected_cash_cents')} -> {s1.get('expected_cash_cents')} {s1.get('cash_in_cents')}")

            skip = {'expected_cash_cents', 'cash_in_cents', 'cash_entries'}
            check('2.2 an entry changes no other summary key',
                  {k: v for k, v in s0.items() if k not in skip} == {k: v for k, v in s1.items() if k not in skip})

            cm, sm = summ(HM)
            check('2.4 manager summary while OPEN: has cash_in_cents + cash_entries, no expected_cash / over_short',
                  cm == 200 and sm.get('cash_in_cents') == 31250 and len(sm.get('cash_entries', [])) == 2
                  and 'expected_cash_cents' not in sm and 'cash_over_short_cents' not in sm, f'{cm} {sorted(sm)}')

            db.session.execute(text(
                "INSERT INTO settings (key, value) VALUES ('cash.count_by_denomination', 'false') "
                "ON CONFLICT (key) DO UPDATE SET value = 'false'"))
            db.session.commit()
            try:
                exp = s1['expected_cash_cents']
                r = client.post(f'{BASE}/close', json={'closing_cash_counted_cents': exp}, headers=HA)
                cc, sc = summ(sid=own)
                check('2.3 legacy close with counted == expected -> closed summary: over/short 0, cash_in_cents 31250',
                      r.status_code == 200 and cc == 200 and sc.get('cash_over_short_cents') == 0
                      and sc.get('cash_in_cents') == 31250 and sc.get('expected_cash_cents') == exp,
                      f"{r.status_code} {sc.get('cash_over_short_cents')}")
                vd = view_diff(own)
                check('2.3b analytics view (v_bola8_flujo_caja) diferencia_mxn == 0.00 for that close, like the POS',
                      vd is not None and vd == Decimal('0.00'), f'view={vd}')
            finally:
                if denom_row is not None:
                    db.session.execute(text("UPDATE settings SET value = :v WHERE key = 'cash.count_by_denomination'"),
                                       {'v': denom_row[0]})
                else:
                    db.session.execute(text("DELETE FROM settings WHERE key = 'cash.count_by_denomination'"))
                db.session.commit()

            r = client.delete(f'{BASE}/entries/{id1}', headers=HA)
            cd, sd = summ(sid=own)
            check('2.5 admin deletes an entry of the closed session -> its expected_cash drops by 30000, over/short follows',
                  r.status_code == 200 and sd.get('expected_cash_cents') == exp - 30000
                  and sd.get('cash_in_cents') == 1250 and sd.get('cash_over_short_cents') == 30000,
                  f"{r.status_code} {sd.get('expected_cash_cents')} {sd.get('cash_over_short_cents')}")
            vd = view_diff(own)
            pos = sd.get('cash_over_short_cents')
            check('2.5b after the delete, the view diferencia_mxn == POS over/short (same sign and amount)',
                  vd is not None and pos is not None and vd == Decimal(pos) / 100, f'view={vd} pos={pos}')

            from app.services import email_report_svc as er  # noqa: E402
            from datetime import datetime, timedelta, timezone as tz  # noqa: E402
            now = datetime.now(tz.utc)
            lbl = '2.6 email: _summary sums the window; html shows "Entradas de efectivo" and the amount only when > 0'
            try:
                es = er._summary(now - timedelta(hours=1), now + timedelta(hours=1))
                es_none = er._summary(now - timedelta(days=400), now - timedelta(days=399))
                h1 = er._build_html('hoy', es, [], [], [], {})
                h0 = er._build_html('hoy', {**es, 'cash_in_cents': 0}, [], [], [], {})
                check(lbl, es.get('cash_in_cents') == 1250 and es_none.get('cash_in_cents') == 0
                      and 'Entradas de efectivo' in h1 and '$12.50' in h1 and 'Entradas de efectivo' not in h0,
                      f"{es.get('cash_in_cents')} {es_none.get('cash_in_cents')}")
            except Exception as e:
                db.session.rollback()
                check(lbl, False, repr(e))
        finally:
            db.session.rollback()
            if own:
                db.session.execute(text("DELETE FROM cash_entries WHERE session_id = :s"), {'s': own})
                db.session.execute(text("DELETE FROM audit_log WHERE entity_id = :s"), {'s': own})
                db.session.execute(text("DELETE FROM cash_sessions WHERE id = :s"), {'s': own})
            db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)"), {'ids': parked})
            db.session.commit()
            closed_sessions = []
    finally:
        db.session.rollback()
        if closed_sessions:
            db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)"),
                               {'ids': closed_sessions})
        has_table = scalar("SELECT to_regclass('cash_entries')") is not None
        if has_table:
            db.session.execute(text("DELETE FROM cash_entries WHERE created_by = ANY(:u) OR authorized_by = ANY(:u)"),
                               {'u': [u.id for u in created_users] + [adm.id]})
        db.session.execute(text("DELETE FROM audit_log WHERE action LIKE 'CASH_ENTRY_%'"))
        if inserted_session:
            if has_table:
                db.session.execute(text("DELETE FROM cash_entries WHERE session_id = :s"), {'s': inserted_session})
            db.session.execute(text("DELETE FROM cash_sessions WHERE id = :s"), {'s': inserted_session})
        for u in created_users:
            db.session.execute(text("DELETE FROM audit_log WHERE user_id = :u"), {'u': u.id})
            db.session.execute(text("DELETE FROM users WHERE id = :u"), {'u': u.id})
        db.session.execute(text("UPDATE users SET pin_hash = :p WHERE id = :i"), {'p': old_admin_pin, 'i': adm.id})
        db.session.commit()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
