"""Ticket lookup by receipt code + owner-only edit of closed-register payments
-- against a SCRATCH database.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Run:

    docker run --rm --entrypoint python --network billar-pos_billiardbar_net \\
        -v "$PWD:/repo" -w /repo/backend \\
        -e DATABASE_URL=postgresql://billiard:billiard_secret@postgres:5432/billar_scratch_t1a \\
        billar-pos-backend -m tests.test_ticket_lookup
"""
import os
import secrets
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.ticket import Ticket  # noqa: E402
from app.models.user import User  # noqa: E402

passed = failed = 0
OPIN = '8462'
MPIN = '5731'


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


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

OWNER_ONLY = 'OWNER_ONLY_CLOSED_SESSION'

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    uid = adm.id
    old_admin_pin_hash = adm.pin_hash
    adm.set_pin(OPIN)
    mgr = User(username='lookup_test_manager', name='Gerente Lookup', role='MANAGER', is_active=True)
    mgr.set_password(secrets.token_urlsafe(16))  # throwaway scratch-DB user
    mgr.set_pin(MPIN)
    db.session.add(mgr)
    db.session.commit()
    mgr_id = mgr.id

    session_inserted = None
    if not scalar("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'"):
        session_inserted = str(uuid.uuid4())
        db.session.execute(text("""INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)
                                   VALUES (:id, CURRENT_DATE, 'OPEN', 0, :u, now())"""),
                           {'id': session_inserted, 'u': uid})
        db.session.commit()
    sess_id = scalar("SELECT id FROM cash_sessions WHERE status = 'OPEN' ORDER BY opened_at DESC LIMIT 1")

    def make_ticket(opened_expr, closed_expr):
        tid = str(uuid.uuid4())
        db.session.execute(text(f"""
            INSERT INTO tickets (id, status, opened_by, ticket_type, payment_type, total_cents, version, opened_at, closed_at)
            SELECT :id, 'CLOSED', :u, 'TABLE', 'CASH', 10000, 1, {opened_expr}, {closed_expr}
            FROM cash_sessions s WHERE s.id = :sid"""), {'id': tid, 'u': uid, 'sid': sess_id})
        return tid

    cur = make_ticket("s.opened_at + interval '1 minute'", "s.opened_at + interval '2 minutes'")
    old = make_ticket("s.opened_at - interval '2 days'", "s.opened_at - interval '2 days' + interval '1 hour'")
    night = make_ticket("s.opened_at - interval '10 minutes'", "s.opened_at + interval '5 minutes'")
    open_t = str(uuid.uuid4())
    db.session.execute(text("""
        INSERT INTO tickets (id, status, opened_by, ticket_type, payment_type, total_cents, version, opened_at)
        SELECT :id, 'OPEN', :u, 'EXPRESS', 'CASH', 3000, 1, s.opened_at + interval '3 minutes'
        FROM cash_sessions s WHERE s.id = :sid"""), {'id': open_t, 'u': uid, 'sid': sess_id})
    db.session.commit()
    made = [cur, old, night, open_t]

    HA = {'Authorization': 'Bearer ' + create_access_token(identity=uid, additional_claims={'role': 'ADMIN'})}
    HM = {'Authorization': 'Bearer ' + create_access_token(identity=mgr_id, additional_claims={'role': 'MANAGER'})}
    HW = {'Authorization': 'Bearer ' + create_access_token(identity=uid, additional_claims={'role': 'WAITER'})}

    def get_t(tid, headers):
        return client.get(f'/api/v1/tickets/{tid}', headers=headers)

    def edit(tid, headers, **body):
        limiter.reset()  # edit-payment is limited to 5/min
        body.setdefault('reason', 'pago equivocado')
        body.setdefault('payment_type', 'CARD')
        return client.post(f'/api/v1/tickets/{tid}/edit-payment', headers=headers, json=body)

    def ptype(tid):
        db.session.expire_all()
        return db.session.get(Ticket, tid).payment_type

    def audits(tid, action):
        return AuditLog.query.filter_by(entity_type='ticket', entity_id=tid, action=action).count()

    def owner_only(r):
        j = r.get_json() or {}
        return r.status_code == 403 and j.get('error') == OWNER_ONLY

    try:
        r = get_t(cur, HM)
        j = r.get_json() or {}
        check('1.1 GET current-session ticket as manager: code is last 6 upper, can_edit_payment True',
              r.status_code == 200 and j.get('code') == cur[-6:].upper() and j.get('can_edit_payment') is True,
              f"{r.status_code} {j.get('code')} {j.get('can_edit_payment')}")

        rm, ra = get_t(old, HM), get_t(old, HA)
        check('1.2 old-session ticket: can_edit_payment False for manager, True for admin',
              (rm.get_json() or {}).get('can_edit_payment') is False
              and (ra.get_json() or {}).get('can_edit_payment') is True,
              f"{(rm.get_json() or {}).get('can_edit_payment')} {(ra.get_json() or {}).get('can_edit_payment')}")

        r = get_t(cur, HW)
        check('1.3 WAITER token: can_edit_payment False',
              (r.get_json() or {}).get('can_edit_payment') is False, f"{r.status_code}")

        r = edit(cur, HM, pin=MPIN)
        check('1.4 manager edit-payment on current-session ticket -> 200, CARD',
              r.status_code == 200 and ptype(cur) == 'CARD', f"{r.status_code} {ptype(cur)}")

        r = edit(old, HM, pin=MPIN)
        check('1.5 manager edit-payment on old ticket -> 403 OWNER_ONLY, still CASH, no bad-pin/edit audit row',
              owner_only(r) and ptype(old) == 'CASH'
              and audits(old, 'TICKET_EDIT_PAYMENT_BAD_PIN') == 0 and audits(old, 'TICKET_EDIT_PAYMENT') == 0,
              f"{r.status_code} {ptype(old)}")

        r = edit(old, HM, pin=OPIN)
        check("1.6 manager with the ADMIN's PIN on old ticket -> still 403 OWNER_ONLY",
              owner_only(r) and ptype(old) == 'CASH', f"{r.status_code} {ptype(old)}")

        r = edit(night, HM, pin=MPIN)
        check('1.7 manager on overnight ticket (opened before the register) -> 403 OWNER_ONLY',
              owner_only(r) and ptype(night) == 'CASH', f"{r.status_code} {ptype(night)}")

        r = edit(old, HA, pin=OPIN)
        check('1.8 admin edit-payment on old ticket -> 200, CARD, one audit row',
              r.status_code == 200 and ptype(old) == 'CARD' and audits(old, 'TICKET_EDIT_PAYMENT') == 1,
              f"{r.status_code} {ptype(old)} {audits(old, 'TICKET_EDIT_PAYMENT')}")

        r = edit(open_t, HM, pin=MPIN)
        check('1.8b manager edit-payment on an OPEN ticket -> 409 TICKET_NOT_CLOSED (not 403)',
              r.status_code == 409 and (r.get_json() or {}).get('error') == 'TICKET_NOT_CLOSED',
              f"{r.status_code} {(r.get_json() or {}).get('error')}")

        open_sessions = [x[0] for x in db.session.execute(
            text("SELECT id FROM cash_sessions WHERE status = 'OPEN'")).all()]
        db.session.execute(text("UPDATE cash_sessions SET status='CLOSED' WHERE id = ANY(:ids)"),
                           {'ids': open_sessions})
        db.session.commit()
        try:
            rm = edit(cur, HM, pin=MPIN, payment_type='CASH')
            ra = edit(cur, HA, pin=OPIN, payment_type='CASH')
            check('1.9 no session open: manager on current ticket -> 403 OWNER_ONLY; admin -> 200',
                  owner_only(rm) and ra.status_code == 200 and ptype(cur) == 'CASH',
                  f"{rm.status_code} {ra.status_code} {ptype(cur)}")
        finally:
            db.session.rollback()
            db.session.execute(text("UPDATE cash_sessions SET status='OPEN' WHERE id = ANY(:ids)"),
                               {'ids': open_sessions})
            db.session.commit()

        r = client.get('/api/v1/cash/current/tickets', headers=HM)
        rows = r.get_json() if r.status_code == 200 else []
        row = next((x for x in rows if x.get('id') == cur), None)
        check('1.10 /cash/current/tickets row for the ticket carries code',
              row is not None and row.get('code') == cur[-6:].upper(),
              f"{r.status_code} {row and row.get('code')}")
        nrow = next((x for x in rows if x.get('id') == night), None)
        check('1.11 /cash/current/tickets: can_edit_payment True for current ticket, False for overnight one (manager)',
              row is not None and row.get('can_edit_payment') is True
              and nrow is not None and nrow.get('can_edit_payment') is False,
              f"{row and row.get('can_edit_payment')} {nrow and nrow.get('can_edit_payment')}")

        # ---- Section 2: GET /tickets/lookup ----
        def lookup(code, headers):
            limiter.reset()
            return client.get('/api/v1/tickets/lookup', headers=headers, query_string={'code': code})

        ccode = cur[-6:].upper()
        r = lookup(ccode, HM)
        rows = r.get_json() if r.status_code == 200 else []
        row = rows[0] if rows else {}
        check('2.1 manager lookup by code -> 200, one row, can_edit_payment and in_current_session True',
              r.status_code == 200 and len(rows) == 1 and row.get('id') == cur
              and row.get('can_edit_payment') is True and row.get('in_current_session') is True
              and row.get('payment_type') is not None and row.get('total_cents') is not None
              and row.get('code') == ccode,
              f"{r.status_code} {len(rows)} {row.get('id') == cur}")

        r = lookup('#' + ccode.lower() + ' ', HM)
        rows = r.get_json() if r.status_code == 200 else []
        check("2.2 code typed as '#abc123 ' (hash, lowercase, space) finds the same single row",
              r.status_code == 200 and len(rows) == 1 and rows[0].get('id') == cur,
              f"{r.status_code} {len(rows)}")

        bad = [lookup(c, HM) for c in ('ABC12', 'ABC1234', 'ABCDEG')]
        check('2.3 codes of 5 chars, 7 chars and a G -> 422 INVALID_CODE each',
              all(x.status_code == 422 and (x.get_json() or {}).get('error') == 'INVALID_CODE' for x in bad),
              str([x.status_code for x in bad]))

        r = lookup(ccode, HW)
        check('2.4 WAITER token -> 403', r.status_code == 403, f"{r.status_code}")

        ocode = old[-6:].upper()
        rm, ra = lookup(ocode, HM), lookup(ocode, HA)
        jm = (rm.get_json() or [{}])[0] if rm.status_code == 200 else {}
        ja = (ra.get_json() or [{}])[0] if ra.status_code == 200 else {}
        check('2.5 old ticket: manager can_edit_payment/in_current_session False; admin can_edit True',
              jm.get('id') == old and jm.get('can_edit_payment') is False and jm.get('in_current_session') is False
              and ja.get('can_edit_payment') is True,
              f"{rm.status_code} {jm.get('can_edit_payment')} {jm.get('in_current_session')} {ja.get('can_edit_payment')}")

        twin = str(uuid.uuid4())[:-6] + cur[-6:]
        made.append(twin)
        db.session.execute(text("""
            INSERT INTO tickets (id, status, opened_by, ticket_type, payment_type, total_cents, version, opened_at, closed_at)
            SELECT :id, 'CLOSED', :u, 'TABLE', 'CASH', 5000, 1, s.opened_at + interval '1 hour', s.opened_at + interval '2 hours'
            FROM cash_sessions s WHERE s.id = :sid"""), {'id': twin, 'u': uid, 'sid': sess_id})
        db.session.commit()
        r = lookup(ccode, HM)
        ids = [x.get('id') for x in (r.get_json() or [])] if r.status_code == 200 else []
        check('2.6 two tickets share the last 6 chars -> both returned, newer first',
              ids == [twin, cur], f"{r.status_code} {ids == [twin, cur]}")

        r = lookup('FFFFFF' if ccode != 'FFFFFF' else '000000', HM)
        check('2.7 unknown valid code -> 200 []', r.status_code == 200 and r.get_json() == [],
              f"{r.status_code} {r.get_json()}")

        r = lookup('3FA9C2\n', HM)
        check("2.8 code with a trailing newline -> 422 INVALID_CODE",
              r.status_code == 422 and (r.get_json() or {}).get('error') == 'INVALID_CODE', f"{r.status_code}")
    finally:
        db.session.rollback()
        ids = made
        db.session.execute(text("DELETE FROM audit_log WHERE entity_type='ticket' AND entity_id = ANY(:ids)"),
                           {'ids': ids})
        db.session.execute(text("DELETE FROM tickets WHERE id = ANY(:ids)"), {'ids': ids})
        db.session.execute(text("DELETE FROM audit_log WHERE user_id = :m"), {'m': mgr_id})
        db.session.execute(text("DELETE FROM users WHERE id = :m"), {'m': mgr_id})
        db.session.execute(text("UPDATE users SET pin_hash = :h WHERE id = :u"),
                           {'h': old_admin_pin_hash, 'u': uid})
        if session_inserted:
            db.session.execute(text("DELETE FROM cash_sessions WHERE id = :i"), {'i': session_inserted})
        db.session.commit()


print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
