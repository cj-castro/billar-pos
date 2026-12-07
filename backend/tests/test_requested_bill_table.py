"""A pool table freed by "cuenta solicitada" can be used again (migration 065).

Bola 8, 6 Dec 2026: a group asked for the bill on a pool table. That stops the
timer and shows the table Disponible, but the unpaid ticket stayed on it; for
three minutes every new ticket on that table, and a move onto it, crashed
(uq_tickets_open_per_resource -> "Transfer failed").

Now the rule ignores tickets whose bill was requested, and paying / moving the
old ticket later does not free the table under the new group.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Passes on a fresh one (init-db + seed.py + migrations).
Run:  python -m tests.test_requested_bill_table
"""
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.resource import PoolTableConfig, Resource  # noqa: E402
from app.models.ticket import Ticket  # noqa: E402
from app.models.user import User  # noqa: E402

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


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    H = {'Authorization': 'Bearer ' + create_access_token(
        identity=adm.id, additional_claims={'role': 'ADMIN', 'name': adm.name})}
    if not scalar("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'"):
        db.session.execute(text("""INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)
                                   VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"""), {'u': adm.id})

    tag = uuid.uuid4().hex[:4].upper()
    tables = []
    for n in (1, 2, 3):
        r = Resource(code=f'Z{n}{tag}', name=f'Mesa prueba {n}', type='POOL_TABLE', status='AVAILABLE')
        db.session.add(r)
        db.session.flush()
        db.session.add(PoolTableConfig(resource_id=r.id, billing_mode='PER_MINUTE', rate_cents=8900,
                                       promo_free_minutes=60))
        tables.append(r.id)
    db.session.commit()
    P1, P2, P3 = tables

    def status(rid):
        db.session.expire_all()
        return db.session.get(Resource, rid).status

    def tk(tid):
        db.session.expire_all()
        return db.session.get(Ticket, tid)

    def open_on(rid, name):
        r = client.post('/api/v1/tickets', headers=H, json={'resource_id': rid, 'customer_name': name})
        return r, (r.get_json() or {}).get('id')

    def pay(tid):
        t = tk(tid)
        return client.post(f'/api/v1/tickets/{tid}/close', headers=H,
                           json={'payment_type': 'CASH', 'tendered_cents': t.total_cents or 0})

    # 1. What happened at the bar: bill requested on P1, then P1 is used again.
    _, A = open_on(P1, 'Grupo A')
    r = client.post(f'/api/v1/tickets/{A}/request-payment', headers=H)
    check('1a. "cuenta solicitada" on P1: the table shows free, the ticket stays open on P1',
          r.status_code == 200 and status(P1) == 'AVAILABLE' and tk(A).status == 'OPEN' and tk(A).resource_id == P1,
          f'{r.status_code} {status(P1)}')
    _, D = open_on(P2, 'Grupo D')
    r = client.post(f'/api/v1/tickets/{D}/transfer', headers=H, json={'target_resource_id': P1})
    check('1b. moving another ticket onto P1 now works (was a crash: "Transfer failed")',
          r.status_code == 200 and tk(D).resource_id == P1 and status(P1) == 'IN_USE' and status(P2) == 'AVAILABLE',
          f'{r.status_code} {r.get_json(silent=True)}')
    pend = [t for t in client.get('/api/v1/tickets/pending-payment', headers=H).get_json() if t['id'] == A]
    check('1c. the pending-payment card still says P1', pend and pend[0]['resource_code'] == f'Z1{tag}',
          f'{pend and pend[0]["resource_code"]}')
    res = next(x for x in client.get('/api/v1/resources', headers=H).get_json() if x['id'] == P1)
    check('1d. the floor shows the new group (D) on P1, not the unpaid ticket', res['active_ticket_id'] == D,
          f'{res["active_ticket_id"]}')

    # 2. Paying the old ticket must not free the table under the new group.
    r = pay(A)
    check('2a. paying the old ticket (A) works', r.status_code == 200 and tk(A).status == 'CLOSED',
          f'{r.status_code} {r.get_json(silent=True)}')
    check('2b. ... and P1 stays IN USE for group D', status(P1) == 'IN_USE' and tk(D).resource_id == P1, status(P1))

    # 3. Opening a new ticket on a table freed by "cuenta solicitada".
    _, E = open_on(P2, 'Grupo E')
    client.post(f'/api/v1/tickets/{E}/request-payment', headers=H)
    r, F = open_on(P2, 'Grupo F')
    check('3a. a new ticket on P2 after "cuenta solicitada" opens (was a crash)',
          r.status_code == 201 and status(P2) == 'IN_USE', f'{r.status_code} {r.get_json(silent=True)}')

    # 4. Taking back the request when another group has the table: refused, clearly.
    r = client.post(f'/api/v1/tickets/{E}/clear-payment-request', headers=H)
    j = r.get_json() or {}
    check('4a. "quitar cuenta solicitada" while F has P2: refused (409) and names the table',
          r.status_code == 409 and j.get('error') == 'RESOURCE_OCCUPIED' and f'Z2{tag}' in j.get('message', '')
          and tk(E).payment_requested is True, f'{r.status_code} {j}')
    # ... and moving the unpaid ticket away does not free P2 under F.
    r = client.post(f'/api/v1/tickets/{E}/transfer', headers=H, json={'target_resource_id': P3})
    check('4b. moving the unpaid ticket E to P3 keeps P2 in use for F',
          r.status_code == 200 and tk(E).resource_id == P3 and status(P2) == 'IN_USE' and status(P3) == 'IN_USE',
          f'{r.status_code} P2={status(P2)} P3={status(P3)}')

    # 5. Taking back the request when the table is still free: the table is held again.
    r = pay(F)
    check('5-. setup: F paid, P2 free', r.status_code == 200 and status(P2) == 'AVAILABLE',
          f'{r.status_code} {r.get_json(silent=True)} {status(P2)}')
    _, G = open_on(P2, 'Grupo G')
    client.post(f'/api/v1/tickets/{G}/request-payment', headers=H)
    r = client.post(f'/api/v1/tickets/{G}/clear-payment-request', headers=H)
    check('5a. "quitar cuenta solicitada" with P2 still free: allowed, and P2 is in use again',
          r.status_code == 200 and tk(G).payment_requested is False and status(P2) == 'IN_USE',
          f'{r.status_code} {status(P2)}')

    # 6. A table that says free while an open ticket holds it: a clear refusal, never a crash.
    db.session.execute(text("UPDATE resources SET status = 'AVAILABLE' WHERE id = :r"), {'r': P2})
    db.session.commit()
    r, _ = open_on(P2, 'Grupo H')
    j = r.get_json(silent=True) or {}
    check('6a. opening on a table held by an open ticket: 409 with a message (not 500)',
          r.status_code == 409 and j.get('error') == 'RESOURCE_OCCUPIED' and 'cuenta abierta' in j.get('message', ''),
          f'{r.status_code} {j}')
    r = client.post(f'/api/v1/tickets/{E}/transfer', headers=H, json={'target_resource_id': P2})
    j = r.get_json(silent=True) or {}
    check('6b. moving onto it: 409 with a message (not "Transfer failed")',
          r.status_code == 409 and j.get('error') == 'RESOURCE_OCCUPIED' and tk(E).resource_id == P3,
          f'{r.status_code} {j}')

    # 7. The database rule still holds for two tickets nobody asked the bill for.
    try:
        db.session.execute(text("""INSERT INTO tickets (id, resource_id, status, ticket_type, opened_by, opened_at,
                                       version, subtotal_cents, discount_cents, pool_time_cents, total_cents,
                                       tip_cents, manual_discount_pct, was_reopened, edited_after_close, payment_requested)
                                   VALUES (gen_random_uuid()::text, :r, 'OPEN', 'TABLE', :u, now(),
                                       1, 0, 0, 0, 0, 0, 0, false, false, false)"""), {'r': P2, 'u': adm.id})
        db.session.commit()
        dup = True
    except IntegrityError:
        db.session.rollback()
        dup = False
    check('7a. two open tickets with no bill requested on one table are still impossible', not dup)
    check('7b. the rule in the database ignores requested bills',
          "payment_requested IS NOT TRUE" in (scalar(
              "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_tickets_open_per_resource'") or ''))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
