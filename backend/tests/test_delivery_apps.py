"""Delivery apps (Uber Eats next to Rappi) -- against a SCRATCH database.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Expects migrations up to 059. Run:

    docker run --rm --entrypoint python --network billar-pos_billiardbar_net \\
        -v "$PWD:/repo" -w /repo/backend \\
        -e DATABASE_URL=postgresql://billiard:billiard_secret@postgres:5432/billar_scratch_t1a \\
        billar-pos-backend -m tests.test_delivery_apps
"""
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from decimal import Decimal  # noqa: E402

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.inventory import InventoryItem  # noqa: E402
from app.models.ticket import Ticket  # noqa: E402
from app.models.user import User  # noqa: E402

passed = failed = 0
OPIN = '8462'
MIGRATION = Path(__file__).resolve().parents[1] / 'migrations' / 'sql' / '059_delivery_apps.sql'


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


def insert_ticket(uid, ticket_type='TABLE', status='OPEN', delivery_app=None, app_total=None):
    tid = str(uuid.uuid4())
    db.session.execute(text("""
        INSERT INTO tickets (id, status, opened_by, ticket_type, rappi_order_id, delivery_app, app_total_cents)
        VALUES (:id, :st, :u, :tt, :ro, :da, :at)"""),
        {'id': tid, 'st': status, 'u': uid, 'tt': ticket_type,
         'ro': 'T-1' if ticket_type == 'DELIVERY' else None, 'da': delivery_app, 'at': app_total})
    return tid


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    uid = adm.id

    # ===== Section 1: migration 059 and the Ticket model =====================
    cols = {r[0]: r[1] for r in db.session.execute(text(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name = 'tickets' AND column_name IN ('delivery_app', 'app_total_cents')")).all()}
    check('1.1 tickets.delivery_app and tickets.app_total_cents exist (integer cents)',
          'delivery_app' in cols and cols.get('app_total_cents') == 'integer', str(cols))

    try:
        insert_ticket(uid, 'DELIVERY', delivery_app='UBER')
        db.session.commit()
        ok = False
    except IntegrityError:
        ok = True
    except Exception as e:  # missing column etc.
        ok = False
        print('   ', type(e).__name__)
    db.session.rollback()
    check("1.2 delivery_app='UBER' is rejected by the check constraint", ok)

    try:
        insert_ticket(uid, 'DELIVERY', delivery_app='RAPPI', app_total=-1)
        db.session.commit()
        ok = False
    except IntegrityError:
        ok = True
    except Exception as e:
        ok = False
        print('   ', type(e).__name__)
    db.session.rollback()
    check('1.3 app_total_cents = -1 is rejected by the check constraint', ok)

    # 1.4 backfill: old DELIVERY tickets become RAPPI; other types stay NULL
    try:
        d_id = insert_ticket(uid, 'DELIVERY', status='CANCELLED')
        t_id = insert_ticket(uid, 'TABLE', status='CANCELLED')
        db.session.commit()
        run_migration()
        db.session.expire_all()
        d_app = scalar("SELECT delivery_app FROM tickets WHERE id = :i", i=d_id)
        t_app = scalar("SELECT delivery_app FROM tickets WHERE id = :i", i=t_id)
        db.session.rollback()  # end the read transaction; the next ALTER TABLE would wait on it
        check('1.4 migration backfills DELIVERY tickets to RAPPI, leaves TABLE tickets NULL',
              d_app == 'RAPPI' and t_app is None, f'delivery={d_app!r} table={t_app!r}')
    except Exception as e:
        db.session.rollback()
        check('1.4 migration backfills DELIVERY tickets to RAPPI, leaves TABLE tickets NULL', False, repr(e))

    # 1.5 idempotent: a second run raises nothing
    try:
        run_migration()
        check('1.5 migration is idempotent (second run raises nothing)', True)
    except Exception as e:
        check('1.5 migration is idempotent (second run raises nothing)', False, repr(e))

    # 1.6 model + to_dict
    try:
        db.session.expire_all()
        tk = Ticket.query.filter_by(id=d_id).first()
        d = tk.to_dict()
        check('1.6 Ticket.to_dict() of a delivery ticket has delivery_app and app_total_cents',
              'delivery_app' in d and 'app_total_cents' in d and d['delivery_app'] == 'RAPPI',
              f"{d.get('delivery_app')!r} {d.get('app_total_cents')!r}")
    except Exception as e:
        check('1.6 Ticket.to_dict() of a delivery ticket has delivery_app and app_total_cents', False, repr(e))

    # cleanup of the rows this section created
    try:
        db.session.execute(text("DELETE FROM tickets WHERE id IN (:a, :b)"), {'a': d_id, 'b': t_id})
        db.session.commit()
    except Exception:
        db.session.rollback()

    # ===== Section 2: open, close and edit-payment carry the app and its total =====
    adm.set_pin(OPIN)
    # Self-made fixture (a fresh CI database has no bar menu): one beer with stock.
    from app.models.inventory import InsumoBase  # noqa: E402
    from app.models.menu import MenuItem  # noqa: E402
    beer = InventoryItem(name='ZZ Delivery Test Beer', unit='bottle', base_unit_key='botella',
                         category='drinks', stock_quantity=0)
    db.session.add(beer)
    db.session.flush()
    mi = MenuItem(category_id=scalar("SELECT id FROM menu_categories LIMIT 1"),
                  name='ZZ Delivery Test Beer', price_cents=6000)
    db.session.add(mi)
    db.session.flush()
    db.session.add(InsumoBase(menu_item_id=mi.id, inventory_item_id=beer.id, quantity=1,
                              deduction_unit_key='botella'))
    db.session.execute(text("SELECT fn_count_adjustment(:i, 50, :u, 'test delivery apps')"),
                       {'i': beer.id, 'u': uid})
    if not scalar("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'"):
        db.session.execute(text("""INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)
                                   VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"""), {'u': uid})
    db.session.commit()
    beer_id, corona_menu = beer.id, mi.id
    HA = {'Authorization': 'Bearer ' + create_access_token(
        identity=uid, additional_claims={'role': 'ADMIN', 'name': adm.name})}

    def stock():
        db.session.expire_all()
        return Decimal(InventoryItem.query.get(beer_id).stock_quantity)

    def open_t(**body):
        return client.post('/api/v1/tickets', headers=HA, json=body)

    def add_send(tid):
        r = client.post(f'/api/v1/tickets/{tid}/items', headers=HA,
                        json={'menu_item_id': corona_menu, 'quantity': 1})
        client.post(f'/api/v1/tickets/{tid}/send-order', headers=HA)
        return r.status_code

    def tk(tid):
        db.session.expire_all()
        return Ticket.query.get(tid)

    def close(tid, headers=None, **body):
        return client.post(f'/api/v1/tickets/{tid}/close', headers=headers or HA, json=body)

    def edit(tid, **body):
        body.setdefault('pin', OPIN)
        body.setdefault('reason', 'faltaba total')
        return client.post(f'/api/v1/tickets/{tid}/edit-payment', headers=HA, json=body)

    r = open_t(ticket_type='DELIVERY', rappi_order_id='U-1', delivery_app='UBER_EATS')
    uber = (r.get_json() or {}).get('id')
    check('2.1 open DELIVERY with delivery_app UBER_EATS -> 201, stored',
          r.status_code == 201 and r.get_json().get('delivery_app') == 'UBER_EATS', f"{r.status_code}")

    r = open_t(ticket_type='DELIVERY', rappi_order_id='R-1')
    rappi = (r.get_json() or {}).get('id')
    check('2.2 open DELIVERY without delivery_app -> RAPPI',
          r.status_code == 201 and r.get_json().get('delivery_app') == 'RAPPI', f"{r.status_code}")

    r = open_t(ticket_type='DELIVERY', rappi_order_id='X-1', delivery_app='uber')
    check('2.3 open with delivery_app "uber" -> 422 INVALID_DELIVERY_APP',
          r.status_code == 422 and r.get_json().get('error') == 'INVALID_DELIVERY_APP', f"{r.status_code}")

    r = open_t(ticket_type='EXPRESS')
    express = (r.get_json() or {}).get('id')
    check('2.4 open EXPRESS -> delivery_app is None',
          r.status_code == 201 and r.get_json().get('delivery_app') is None, f"{r.status_code}")

    s0 = stock()
    add_send(rappi)
    s1 = stock()
    add_send(uber)
    s2 = stock()
    r = close(uber, payment_type='EXTERNAL', tip_cents=0, app_total_cents=15900)
    u = tk(uber)
    price = scalar("SELECT price_cents FROM menu_items WHERE id = :i", i=corona_menu)
    check('2.5 Uber Eats order: stock drops like Rappi; close stores app_total, total_cents stays at menu price',
          r.status_code == 200 and (s0 - s1) > 0 and (s0 - s1) == (s1 - s2)
          and u.app_total_cents == 15900 and u.total_cents == price,
          f"{r.status_code} drop rappi {s0 - s1} uber {s1 - s2} total {u.total_cents}")

    total = tk(rappi).total_cents
    r = client.post(f'/api/v1/tickets/{rappi}/close', headers={**HA, 'Idempotency-Key': 'k-259'},
                    json={'payment_type': 'EXTERNAL', 'tip_cents': 0, 'expected_total_cents': total})
    check('2.6 mobile-style close (Idempotency-Key, no app_total_cents) -> 200, app_total_cents None',
          r.status_code == 200 and tk(rappi).app_total_cents is None, f"{r.status_code}")

    r = close(express, payment_type='CASH', tip_cents=0, app_total_cents=500)
    check('2.7 CASH close of EXPRESS with app_total_cents -> 422 APP_TOTAL_DELIVERY_ONLY, still OPEN',
          r.status_code == 422 and r.get_json().get('error') == 'APP_TOTAL_DELIVERY_ONLY'
          and tk(express).status == 'OPEN', f"{r.status_code}")

    r = open_t(ticket_type='DELIVERY', rappi_order_id='R-2')
    bad = r.get_json()['id']
    codes = []
    for v in (-5, 'abc', 0, 1.5):
        rr = close(bad, payment_type='EXTERNAL', tip_cents=0, app_total_cents=v)
        codes.append((rr.status_code, (rr.get_json() or {}).get('error')))
    check('2.8 EXTERNAL close with -5, "abc", 0, 1.5 -> 422 INVALID_AMOUNT each, still OPEN',
          all(c == (422, 'INVALID_AMOUNT') for c in codes) and tk(bad).status == 'OPEN', str(codes))

    def audits(tid):
        return AuditLog.query.filter_by(entity_type='ticket', entity_id=tid,
                                        action='TICKET_EDIT_PAYMENT').all()

    r = edit(rappi, app_total_cents=12000)
    t = tk(rappi)
    rows = audits(rappi)
    check('2.9 edit-payment sets app_total_cents, NOT edited_after_close (app total only), one audit row',
          r.status_code == 200 and t.app_total_cents == 12000 and not t.edited_after_close
          and len(rows) == 1 and (rows[0].after_state or {}).get('app_total_cents') == 12000,
          f"{r.status_code} {r.get_json()}")

    r = edit(rappi, app_total_cents=None)
    rows = audits(rappi)
    newest = max(rows, key=lambda x: x.created_at)
    check('2.10 edit-payment with null clears app_total_cents and is audited',
          r.status_code == 200 and tk(rappi).app_total_cents is None and len(rows) == 2
          and (newest.before_state or {}).get('app_total_cents') == 12000
          and (newest.after_state or {}).get('app_total_cents') is None,
          f"{r.status_code} {len(rows)} audit rows")

    r = close(express, payment_type='CASH', tip_cents=0)
    r = edit(express, app_total_cents=500)
    check('2.11 edit-payment app_total_cents on closed EXPRESS -> 422 APP_TOTAL_DELIVERY_ONLY',
          tk(express).status == 'CLOSED' and r.status_code == 422
          and r.get_json().get('error') == 'APP_TOTAL_DELIVERY_ONLY', f"{r.status_code} {r.get_json()}")

    # 2.12 a reopened order must not keep the old app total
    r1 = client.post(f'/api/v1/tickets/{uber}/reopen', headers=HA, json={'reason': 'corregir pedido'})
    reopened_none = tk(uber).app_total_cents is None
    total_u = tk(uber).total_cents
    r2 = client.post(f'/api/v1/tickets/{uber}/close', headers={**HA, 'Idempotency-Key': 'k-2412'},
                     json={'payment_type': 'EXTERNAL', 'tip_cents': 0, 'expected_total_cents': total_u})
    check('2.12 reopen clears app_total_cents; a mobile-style re-close leaves it None',
          r1.status_code == 200 and reopened_none and r2.status_code == 200
          and tk(uber).app_total_cents is None, f"reopen {r1.status_code} close {r2.status_code}")

    # 2.13 invalid app totals on a CLOSED delivery order are rejected, value unchanged
    from app.extensions import limiter  # noqa: E402
    limiter.reset()  # edit-payment is limited to 5/min
    r = edit(rappi, app_total_cents=7000)
    codes = []
    for v in (-5, 0, 'abc', 1.5):
        rr = edit(rappi, app_total_cents=v)
        codes.append((rr.status_code, (rr.get_json() or {}).get('error'), tk(rappi).app_total_cents))
    check('2.13 edit-payment on CLOSED delivery with -5, 0, "abc", 1.5 -> 422 INVALID_AMOUNT, value unchanged',
          r.status_code == 200 and all(c == (422, 'INVALID_AMOUNT', 7000) for c in codes), str(codes))
    limiter.reset()
    edit(rappi, app_total_cents=None)

    # 2.14 only app-total edits skip the flag; any payment field in the edit still sets it
    flag_after_app_only = tk(rappi).edited_after_close
    r = edit(rappi, app_total_cents=9000, tendered_cents=tk(rappi).total_cents + 1)
    newest = max(audits(rappi), key=lambda x: x.created_at)
    check('2.14 app-total-only edits leave edited_after_close false; app total + tendered sets it, audited',
          flag_after_app_only is False and r.status_code == 200 and tk(rappi).edited_after_close is True
          and set((newest.after_state or {}).keys()) >= {'app_total_cents', 'tendered_cents'},
          f"before={flag_after_app_only} {r.status_code} {r.get_json()}")
    limiter.reset()
    edit(rappi, app_total_cents=None)

    # ===== Section 3: per-app numbers in GET /analytics/cash-flow ============
    from datetime import date, timedelta  # noqa: E402
    HM = {'Authorization': 'Bearer ' + create_access_token(
        identity=uid, additional_claims={'role': 'MANAGER', 'name': 'Gerente'})}
    cf_url = (f"/api/v1/analytics/cash-flow?from={date.today() - timedelta(days=1)}"
              f"&to={date.today() + timedelta(days=1)}")

    def por_app():
        r = client.get(cf_url, headers=HA)
        body = r.get_json() or {}
        return r, body.get('por_app'), {x['app']: x for x in (body.get('por_app') or [])}

    r0, list0, before = por_app()
    check('3.1 cash-flow response has por_app', r0.status_code == 200 and isinstance(list0, list),
          f"{r0.status_code}")

    def field(rows, app_, key):
        return (rows.get(app_) or {}).get(key, 0)

    u_ok = open_t(ticket_type='DELIVERY', rappi_order_id='U-30', delivery_app='UBER_EATS').get_json()['id']
    add_send(u_ok)
    close(u_ok, payment_type='EXTERNAL', tip_cents=0, app_total_cents=15900)
    u_ok_total = tk(u_ok).total_cents
    u_cancel = open_t(ticket_type='DELIVERY', rappi_order_id='U-31', delivery_app='UBER_EATS').get_json()['id']
    db.session.execute(text("UPDATE tickets SET status = 'CANCELLED' WHERE id = :i"), {'i': u_cancel})
    db.session.commit()
    open_t(ticket_type='DELIVERY', rappi_order_id='U-32', delivery_app='UBER_EATS')  # stays OPEN
    r_ok = open_t(ticket_type='DELIVERY', rappi_order_id='R-30').get_json()['id']
    add_send(r_ok)
    close(r_ok, headers={**HA, 'Idempotency-Key': 'k-330'}, payment_type='EXTERNAL', tip_cents=0,
          expected_total_cents=tk(r_ok).total_cents)
    r_ok_total = tk(r_ok).total_cents

    r1, list1, after = por_app()

    def delta(app_, key):
        return field(after, app_, key) - field(before, app_, key)

    check('3.2 UBER_EATS deltas count only the closed order; app total and difference add up',
          r1.status_code == 200
          and delta('UBER_EATS', 'pedidos') == 1 and delta('UBER_EATS', 'total_app_cents') == 15900
          and delta('UBER_EATS', 'pedidos_con_total') == 1 and delta('UBER_EATS', 'pedidos_sin_total') == 0
          and delta('UBER_EATS', 'ventas_menu_cents') == u_ok_total
          and delta('UBER_EATS', 'diferencia_cents') == 15900 - u_ok_total,
          f"deltas {[(k, delta('UBER_EATS', k)) for k in ('pedidos', 'total_app_cents', 'pedidos_con_total', 'pedidos_sin_total', 'ventas_menu_cents', 'diferencia_cents')]}")
    check('3.2b RAPPI mobile-style order counts as sin_total and stays out of the difference',
          delta('RAPPI', 'pedidos') == 1 and delta('RAPPI', 'pedidos_sin_total') == 1
          and delta('RAPPI', 'total_app_cents') == 0 and delta('RAPPI', 'diferencia_cents') == 0
          and delta('RAPPI', 'ventas_menu_cents') == r_ok_total,
          f"{after.get('RAPPI')}")
    check('3.2c rows are ordered RAPPI then UBER_EATS',
          [x['app'] for x in (list1 or [])] == ['RAPPI', 'UBER_EATS'], f"{[x['app'] for x in (list1 or [])]}")

    r = client.get(cf_url, headers=HM)
    check('3.3 MANAGER gets the same denial as other cash-flow calls (403)',
          r.status_code == 403 and r.get_json().get('error') == 'FORBIDDEN', f"{r.status_code}")


print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
