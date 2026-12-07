"""Servir sin: a dish can be sold without ingredients marked "se puede omitir".

Task 1 (migration 066): insumos_base.can_omit and ticket_line_items.omitted_items.
Later sections of this file (added by later tasks) reuse make_dish() and open_ticket().

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Passes on a fresh one (init-db + seed.py + migrations).
Run:  python -m tests.test_serve_without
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

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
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
        db.session.commit()

    tag = uuid.uuid4().hex[:6].upper()
    state = {'cat': None, 'n': 0}

    def make_dish(lines):
        """lines: [(name, recipe_qty, stock, can_omit)] -> (menu_item_id, {name: inventory_item_id})."""
        from app.models.inventory import InsumoBase, InventoryItem
        from app.models.menu import MenuCategory, MenuItem
        if state['cat'] is None:
            cat = MenuCategory(name=f'ZZ Sin {tag}', routing='KITCHEN')
            db.session.add(cat)
            db.session.flush()
            state['cat'] = cat.id
        state['n'] += 1
        mi = MenuItem(category_id=state['cat'], name=f'ZZ Plato {tag}-{state["n"]}', price_cents=5000)
        db.session.add(mi)
        db.session.flush()
        ids = {}
        for name, qty, stock, can_omit in lines:
            inv = InventoryItem(name=f'ZZ {name} {tag}-{state["n"]}', unit='pieza',
                                base_unit_key='pieza', category='food', stock_quantity=stock)
            db.session.add(inv)
            db.session.flush()
            db.session.add(InsumoBase(menu_item_id=mi.id, inventory_item_id=inv.id, quantity=qty,
                                      deduction_unit_key='pieza', can_omit=bool(can_omit)))
            ids[name] = inv.id
        db.session.commit()
        return mi.id, ids

    def open_ticket():
        """A ticket that does not need a table (express)."""
        r = client.post('/api/v1/tickets', headers=H, json={'ticket_type': 'EXPRESS', 'customer_name': f'prueba {tag}'})
        return r.get_json()['id']

    # ── 1. Schema, model, recipe flag ────────────────────────────────────────
    def has_col(t, c):
        return bool(scalar("SELECT 1 FROM information_schema.columns WHERE table_name=:t AND column_name=:c",
                           t=t, c=c))

    check('1a insumos_base.can_omit and ticket_line_items.omitted_items exist',
          has_col('insumos_base', 'can_omit') and has_col('ticket_line_items', 'omitted_items'))

    # Dish via the helper's pieces, but links created through the API.
    from app.models.inventory import InventoryItem
    from app.models.menu import MenuCategory, MenuItem
    cat = MenuCategory(name=f'ZZ Sin api {tag}', routing='KITCHEN')
    db.session.add(cat)
    db.session.flush()
    mi = MenuItem(category_id=cat.id, name=f'ZZ Api plato {tag}', price_cents=5000)
    inv = InventoryItem(name=f'ZZ Api insumo {tag}', unit='pieza', base_unit_key='pieza',
                        category='food', stock_quantity=10)
    db.session.add_all([mi, inv])
    db.session.commit()
    MI, INV = mi.id, inv.id

    def post(**extra):
        body = {'menu_item_id': MI, 'inventory_item_id': INV, 'quantity': 1}
        body.update(extra)
        r = client.post('/api/v1/inventory/insumos-base', headers=H, json=body)
        return r, (r.get_json() or {})

    r, j = post()
    check('1d new link without can_omit -> False', r.status_code in (200, 201) and j.get('can_omit') is False,
          f'{r.status_code} {j}')
    r, j = post(can_omit=True)
    check('1b POST can_omit true -> True', r.status_code in (200, 201) and j.get('can_omit') is True,
          f'{r.status_code} {j}')
    g = client.get(f'/api/v1/inventory/insumos-base/{MI}', headers=H).get_json()
    check('1b GET returns can_omit', len(g) == 1 and g[0].get('can_omit') is True, str(g))
    r, j = post(quantity=2)
    check('1c re-POST without can_omit keeps True', j.get('can_omit') is True and float(j.get('quantity')) == 2.0,
          f'{r.status_code} {j}')
    r, j = post(can_omit=False)
    check('1d POST can_omit false -> False', j.get('can_omit') is False, f'{r.status_code} {j}')
    check('1e schema_migrations has 066', bool(scalar("SELECT 1 FROM schema_migrations WHERE version='066'")))

    m2, ids2 = make_dish([('Queso', 1, 5, True), ('Pan', 1, 5, False)])
    check('helper make_dish stores can_omit',
          scalar("SELECT can_omit FROM insumos_base WHERE menu_item_id=:m AND inventory_item_id=:i",
                 m=m2, i=ids2['Queso']) is True)
    tid = open_ticket()
    check('helper open_ticket returns an id', bool(tid))

    # ── 2. Stock engine leaves omitted ingredients out ───────────────────────
    from app.models.inventory import InventoryItem as _Inv
    from app.models.menu import MenuItem as _MI
    from app.models.ticket import TicketLineItem as _TLI
    from app.services import inventory_svc as _isvc
    from app.services import ticket_ops_svc as _ops

    def stock(iid):
        db.session.expire_all()
        return float(_Inv.query.get(iid).stock_quantity)

    def make_line(tid, mi_id, qty, omitted):
        li = _TLI(ticket_id=tid, menu_item_id=mi_id, item_name='ZZ plato', quantity=qty,
                  unit_price_cents=5000, status='PENDING', routing_dest='KITCHEN', omitted_items=omitted)
        db.session.add(li)
        db.session.flush()
        return li

    m2a, i2a = make_dish([('Pan', 1, 10, False), ('Salchicha', 1, 10, False), ('Cebolla', 1, 0, True)])
    dish = _MI.query.get(m2a)
    onion = i2a['Cebolla']
    check('2a short omittable ingredient is a shortage without omit_ids',
          [x.get('inventory_item_id') for x in _isvc.check_stock_for_item(dish, [], 1)] == [onion])
    check('2a omit_ids hides that shortage', _isvc.check_stock_for_item(dish, [], 1, omit_ids=frozenset({onion})) == [])

    tid2 = open_ticket()
    omitted = [{'inventory_item_id': onion, 'name': 'Cebolla'}]
    li = make_line(tid2, m2a, 1, omitted)
    check('2b omitted_ids helper', _isvc.omitted_ids(li) == frozenset({onion}))
    _isvc.consume_for_line_item(li, adm.id)
    db.session.commit()
    check('2b bun and sausage deducted', stock(i2a['Pan']) == 9 and stock(i2a['Salchicha']) == 9)
    check('2b omitted onion untouched', stock(onion) == 0)
    check('2b no movement for onion', scalar("SELECT count(*) FROM inventory_movements WHERE inventory_item_id=:i AND reference_id=:r",
                                             i=onion, r=li.id) == 0)
    check('2b no sale_item_costs for onion', scalar("SELECT count(*) FROM sale_item_costs WHERE inventory_item_id=:i AND ticket_line_item_id=:r",
                                                    i=onion, r=li.id) == 0)

    li.quantity = 2
    _isvc.consume_for_line_item(li, adm.id, units=1)
    db.session.commit()
    check('2c quantity increase deducts others, onion still untouched',
          stock(i2a['Pan']) == 8 and stock(onion) == 0)

    _isvc.reverse_for_line_item(li, adm.id)
    db.session.commit()
    check('2d reverse restores bun and sausage, onion unchanged',
          stock(i2a['Pan']) == 10 and stock(i2a['Salchicha']) == 10 and stock(onion) == 0)

    # 2e partial move copies omitted_items
    src, dst = open_ticket(), open_ticket()
    from app.models.ticket import Ticket as _T
    ln = make_line(src, m2a, 2, omitted)
    db.session.commit()
    res = _ops.move_lines(_T.query.get(src), _T.query.get(dst), [(ln, 1)])
    db.session.commit()
    newln = _TLI.query.get(res[0]['new_line_item_id'])
    check('2e partial move copies omitted_items', newln.omitted_items == ln.omitted_items == omitted,
          str(newln.omitted_items))

    # Modifier rules are never skipped, even for an omitted inventory item
    from app.models.menu import Modifier, ModifierGroup
    from app.models.inventory import ModifierInventoryRule
    grp = ModifierGroup(name=f'ZZ g {tag}')
    db.session.add(grp)
    db.session.flush()
    mod = Modifier(modifier_group_id=grp.id, name='ZZ extra cebolla', price_cents=0)
    db.session.add(mod)
    db.session.flush()
    db.session.add(ModifierInventoryRule(modifier_id=mod.id, inventory_item_id=onion, quantity=1))
    db.session.commit()
    need = _isvc._needed_for(m2a, [{'modifier_id': mod.id}], 1, omit_ids=frozenset({onion}))
    check('2f modifier rule for an omitted item is still counted', float(need.get(onion, 0)) == 1.0, str(need))
    need = _isvc._needed_for(m2a, [], 1, omit_ids=frozenset({onion}))
    check('2f recipe row for the omitted item is skipped', onion not in need, str(need))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
