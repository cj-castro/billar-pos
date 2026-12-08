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

    # ── 3. POST /tickets/<id>/items offers and honours "servir sin" ──────────
    STALE_MSG = 'Ya hay existencias de algo que ibas a quitar; vuelve a agregar el platillo.'

    def add(tid, mi_id, idem=None, **extra):
        body = {'menu_item_id': mi_id}
        body.update(extra)
        hdrs = dict(H)
        if idem:
            hdrs['Idempotency-Key'] = idem
        r = client.post(f'/api/v1/tickets/{tid}/items', headers=hdrs, json=body)
        db.session.expire_all()
        return r, (r.get_json() or {})

    def lines_on(tid):
        return scalar("SELECT count(*) FROM ticket_line_items WHERE ticket_id=:t", t=tid)

    def version_of(tid):
        return scalar("SELECT version FROM tickets WHERE id=:t", t=tid)

    def inv_name(iid):
        return scalar("SELECT name FROM inventory_items WHERE id=:i", i=iid)

    # Hot-dog-like dish: bun and sausage required, onion and tomato optional.
    m3, i3 = make_dish([('Pan', 1, 10, False), ('Salchicha', 1, 10, False),
                        ('Cebolla', 1, 0, True), ('Tomate', 1, 0, True)])
    on3, to3 = i3['Cebolla'], i3['Tomate']
    t3 = open_ticket()

    # 3a only optional ingredients short -> 422 with can_serve_without
    r, j = add(t3, m3, idem=f'sw3a{tag}')
    csw = j.get('can_serve_without') or []
    check('3a 422 OUT_OF_STOCK', r.status_code == 422 and j.get('error') == 'OUT_OF_STOCK', f'{r.status_code} {j}')
    check('3a shortages as before',
          sorted(s.get('inventory_item_id') for s in j.get('shortages', [])) == sorted([on3, to3])
          and all({'name', 'available', 'needed'} <= set(s) for s in j.get('shortages', []))
          and j.get('message', '').startswith('Sin inventario suficiente: '), str(j))
    check('3a can_serve_without names exactly onion and tomato',
          sorted(c.get('inventory_item_id') for c in csw) == sorted([on3, to3])
          and {c.get('name') for c in csw} == {inv_name(on3), inv_name(to3)}, str(csw))
    check('3a available == 0 for both', len(csw) == 2 and all(c.get('available') == 0 for c in csw), str(csw))
    check('3a nothing added', lines_on(t3) == 0)

    # 3b a required ingredient also short -> blocked, no can_serve_without
    m3b, i3b = make_dish([('Pan', 1, 10, False), ('Salchicha', 1, 0, False),
                          ('Cebolla', 1, 0, True), ('Tomate', 1, 0, True)])
    r, j = add(t3, m3b)
    check('3b required short -> 422 without can_serve_without',
          r.status_code == 422 and j.get('error') == 'OUT_OF_STOCK' and 'can_serve_without' not in j, str(j))

    # 3c resend with serve_without (same idempotency key) -> 201 without them
    v_before = version_of(t3)
    r, j = add(t3, m3, idem=f'sw3a{tag}', serve_without=[on3, to3], notes='bien dorado')
    want_note = f'sin {inv_name(on3).lower()}, sin {inv_name(to3).lower()} · bien dorado'
    check('3c 201', r.status_code == 201, f'{r.status_code} {j}')
    check('3c note "sin a, sin b · waiter note"', j.get('notes') == want_note, repr(j.get('notes')))
    check('3c omitted_items has both',
          sorted(o.get('inventory_item_id') for o in (j.get('omitted_items') or [])) == sorted([on3, to3])
          and {o.get('name') for o in j.get('omitted_items') or []} == {inv_name(on3), inv_name(to3)},
          str(j.get('omitted_items')))
    check('3c bun and sausage deducted', stock(i3['Pan']) == 9 and stock(i3['Salchicha']) == 9)
    check('3c onion and tomato untouched', stock(on3) == 0 and stock(to3) == 0)
    li3 = j.get('id')
    check('3c no movement or sale cost for onion/tomato',
          scalar("SELECT count(*) FROM inventory_movements WHERE reference_id=:r AND inventory_item_id IN (:a, :b)",
                 r=li3, a=on3, b=to3) == 0
          and scalar("SELECT count(*) FROM sale_item_costs WHERE ticket_line_item_id=:r AND inventory_item_id IN (:a, :b)",
                     r=li3, a=on3, b=to3) == 0)
    check('3c ticket version bumped', version_of(t3) == v_before + 1)
    aud = scalar("SELECT after_state::text FROM audit_log WHERE entity_id=:r AND action='ITEM_ADD'", r=li3) or ''
    check('3c audit ITEM_ADD carries omitted_items', on3 in aud and to3 in aud, aud[:200])

    # 3d a required ingredient in serve_without -> 409, nothing added, version unchanged
    n_before, v_before = lines_on(t3), version_of(t3)
    r, j = add(t3, m3, serve_without=[i3['Pan']])
    check('3d required ingredient -> 409 SERVE_WITHOUT_STALE',
          r.status_code == 409 and j.get('error') == 'SERVE_WITHOUT_STALE' and j.get('message') == STALE_MSG,
          f'{r.status_code} {j}')
    check('3d no new line, version unchanged', lines_on(t3) == n_before and version_of(t3) == v_before)
    check('3d bun not deducted', stock(i3['Pan']) == 9)

    # 3e onion restocked meanwhile -> 409, nothing added
    db.session.execute(text("UPDATE inventory_items SET stock_quantity=100 WHERE id=:i"), {'i': on3})
    db.session.commit()
    r, j = add(t3, m3, serve_without=[on3, to3])
    check('3e ingredient no longer short -> 409', r.status_code == 409 and j.get('error') == 'SERVE_WITHOUT_STALE',
          f'{r.status_code} {j}')
    check('3e nothing added or deducted', lines_on(t3) == n_before and version_of(t3) == v_before
          and stock(on3) == 100 and stock(i3['Pan']) == 9)

    # 3f quantity 2 with onion for 1 -> asked (available > 0), resend leaves it out of both
    m3f, i3f = make_dish([('Pan', 1, 10, False), ('Cebolla', 1, 1, True)])
    on3f = i3f['Cebolla']
    r, j = add(t3, m3f, quantity=2)
    csw = j.get('can_serve_without') or []
    check('3f 422 asks with onion available > 0',
          r.status_code == 422 and [c.get('inventory_item_id') for c in csw] == [on3f]
          and csw[0].get('available') == 1, str(j))
    r, j = add(t3, m3f, quantity=2, serve_without=[on3f])
    check('3f resend -> 201, onion untouched, bun -2',
          r.status_code == 201 and stock(on3f) == 1 and stock(i3f['Pan']) == 8
          and j.get('notes') == f'sin {inv_name(on3f).lower()}', f'{r.status_code} {j}')

    # 3g a chosen modifier uses the short onion -> blocked, and serve_without refused
    m3g, i3g = make_dish([('Pan', 1, 10, False), ('Cebolla', 1, 0, True)])
    on3g = i3g['Cebolla']
    g3 = ModifierGroup(name=f'ZZ g3 {tag}')
    db.session.add(g3)
    db.session.flush()
    mod3 = Modifier(modifier_group_id=g3.id, name='ZZ con cebolla asada', price_cents=0)
    db.session.add(mod3)
    db.session.flush()
    db.session.add(ModifierInventoryRule(modifier_id=mod3.id, inventory_item_id=on3g, quantity=1))
    db.session.execute(text("INSERT INTO menu_item_modifier_groups (menu_item_id, modifier_group_id) VALUES (:m, :g)"),
                       {'m': m3g, 'g': g3.id})
    db.session.commit()
    r, j = add(t3, m3g, modifiers=[{'modifier_id': mod3.id}])
    check('3g modifier uses the short onion -> 422 without can_serve_without',
          r.status_code == 422 and j.get('error') == 'OUT_OF_STOCK' and 'can_serve_without' not in j, str(j))
    r, j = add(t3, m3g, modifiers=[{'modifier_id': mod3.id}], serve_without=[on3g])
    check('3g serve_without an ingredient a chosen modifier uses -> 409',
          r.status_code == 409 and j.get('error') == 'SERVE_WITHOUT_STALE', f'{r.status_code} {j}')
    r, j = add(t3, m3g)
    check('3g without the modifier it is offered',
          r.status_code == 422 and [c.get('inventory_item_id') for c in j.get('can_serve_without') or []] == [on3g],
          str(j))

    # 3h a dish with no optional lines -> body keys exactly as today
    m3h, i3h = make_dish([('Pan', 1, 0, False), ('Salchicha', 1, 10, False)])
    r, j = add(t3, m3h)
    check('3h no optional lines -> keys error/message/shortages only',
          r.status_code == 422 and set(j) == {'error', 'message', 'shortages'}, str(j))

    # 3i malformed serve_without -> 422 VALIDATION, nothing added
    n_before = lines_on(t3)
    for bad in ('x', [1], {'a': 1}, [None]):
        r, j = add(t3, m3, serve_without=bad)
        check(f'3i serve_without={bad!r} -> 422 VALIDATION',
              r.status_code == 422 and j.get('error') == 'VALIDATION', f'{r.status_code} {j}')
    check('3i nothing added', lines_on(t3) == n_before)

    # 3j empty serve_without behaves like a plain add (onion was restocked to 100
    # in 3e; tomato is restocked to 100 here, so nothing is short)
    db.session.execute(text("UPDATE inventory_items SET stock_quantity=100 WHERE id=:i"), {'i': to3})
    db.session.commit()
    r, j = add(t3, m3, serve_without=[], notes='bien dorado')
    check('3j empty serve_without -> plain add, note untouched, no omitted_items',
          r.status_code == 201 and j.get('notes') == 'bien dorado' and j.get('omitted_items') == [],
          f'{r.status_code} {j}')

    # ── 4. GET /inventory/stock-check lists dishes that can be served without ──
    def stock_check():
        return client.get('/api/v1/inventory/stock-check', headers=H).get_json()

    def inv_name(iid):
        return scalar("SELECT name FROM inventory_items WHERE id=:i", i=iid)

    m4, i4 = make_dish([('Pan', 1, 10, False), ('Cebolla', 1, 0, True),
                        ('Tomate', 1, 0, True), ('Salchicha', 1, 10, False)])
    j = stock_check()
    check('4a short optional lines -> blocked and offered, names sorted',
          m4 in j['blocked_items'] and j.get('serve_without', {}).get(m4)
          == sorted([inv_name(i4['Cebolla']), inv_name(i4['Tomate'])])
          and j['remaining_by_item'].get(m4) == 0, str(j.get('serve_without', {}).get(m4)))

    db.session.execute(text("UPDATE inventory_items SET stock_quantity=0 WHERE id=:i"), {'i': i4['Salchicha']})
    db.session.commit()
    j = stock_check()
    check('4b a required line short too -> blocked, not offered',
          m4 in j['blocked_items'] and m4 not in j.get('serve_without', {}))

    db.session.execute(text("UPDATE inventory_items SET stock_quantity=10 WHERE id IN :ids"),
                       {'ids': tuple(i4.values())})
    db.session.commit()
    j = stock_check()
    check('4c all in stock -> in neither',
          m4 not in j['blocked_items'] and m4 not in j.get('serve_without', {}))
    check('4c serve_without key always present as an object', isinstance(j.get('serve_without'), dict))

    # ── 5. Final-review fixes ────────────────────────────────────────────────
    from app.models.inventory import InventoryConversion
    from app.models.user import User as _U

    def set_cost(iid, cents):
        db.session.execute(text("UPDATE inventory_items SET unit_cost_cents=:c WHERE id=:i"), {'c': cents, 'i': iid})
        db.session.commit()

    def snapshot(line_id):
        db.session.expire_all()
        return scalar("SELECT cost_snapshot_cents FROM ticket_line_items WHERE id=:l", l=line_id)

    def sic_sum(line_id):
        return int(scalar("SELECT COALESCE(SUM(total_cost_cents), 0) FROM sale_item_costs WHERE ticket_line_item_id=:l",
                          l=line_id))

    def close(tid):
        total = scalar("SELECT total_cents FROM tickets WHERE id=:t", t=tid) or 0
        r = client.post(f'/api/v1/tickets/{tid}/close', headers=H,
                        json={'payment_type': 'CASH', 'tendered_cents': int(total) + 100000, 'tip_cents': 0})
        db.session.expire_all()
        return r

    # 5a (item 1) an optional ingredient that an automatic parent (a pack, a
    # bottle) can still supply is NOT short: serve_without for it -> 409.
    m5a, i5a = make_dish([('Pan', 1, 10, False), ('Suelto', 1, 0, True)])
    child = i5a['Suelto']
    pack = _Inv(name=f'ZZ Cajetilla {tag}', unit='pieza', base_unit_key='pieza', category='food', stock_quantity=5)
    db.session.add(pack)
    db.session.flush()
    pack_id = pack.id
    conv = InventoryConversion(from_item_id=pack_id, to_item_id=child, ratio=20,
                               conversion_type='PACK_TO_LOOSE', is_automatic=True, is_active=True)
    db.session.add(conv)
    db.session.commit()
    conv_id = conv.id
    t5 = open_ticket()
    n_before, v_before = lines_on(t5), version_of(t5)
    r, j = add(t5, m5a, serve_without=[child])
    check('5a optional ingredient with an automatic parent in stock -> 409 SERVE_WITHOUT_STALE',
          r.status_code == 409 and j.get('error') == 'SERVE_WITHOUT_STALE', f'{r.status_code} {j}')
    check('5a nothing added or deducted',
          lines_on(t5) == n_before and version_of(t5) == v_before
          and stock(child) == 0 and stock(pack_id) == 5 and stock(i5a['Pan']) == 10)
    # Leave no active automatic conversion behind for later tests.
    db.session.execute(text("UPDATE inventory_conversions SET is_active=false WHERE id=:c"), {'c': conv_id})
    db.session.commit()

    # 5i (ruling on item 1) an optional ingredient with an automatic parent is
    # never offered, whatever the parent's stock: both at 0 -> plain 422, and
    # the menu's stock-check does not list the dish as "Hoy sin".
    m5i, i5i = make_dish([('Pan', 1, 10, False), ('Suelto', 1, 0, True)])
    pack2 = _Inv(name=f'ZZ Cajetilla vacia {tag}', unit='pieza', base_unit_key='pieza', category='food',
                 stock_quantity=0)
    db.session.add(pack2)
    db.session.flush()
    conv2 = InventoryConversion(from_item_id=pack2.id, to_item_id=i5i['Suelto'], ratio=20,
                                conversion_type='PACK_TO_LOOSE', is_automatic=True, is_active=True)
    db.session.add(conv2)
    db.session.commit()
    conv2_id = conv2.id
    r, j = add(t5, m5i)
    check('5i optional ingredient with an automatic parent, both at 0 -> 422 without can_serve_without',
          r.status_code == 422 and j.get('error') == 'OUT_OF_STOCK' and 'can_serve_without' not in j, str(j))
    j = stock_check()
    check('5i stock-check: blocked, and no "Hoy sin" for it',
          m5i in j['blocked_items'] and m5i not in j.get('serve_without', {}),
          str(j.get('serve_without', {}).get(m5i)))
    db.session.execute(text("UPDATE inventory_conversions SET is_active=false WHERE id=:c"), {'c': conv2_id})
    db.session.commit()

    # 5b (item 2) every recipe line optional and short -> not offered, and
    # serve_without for all of them is refused (the dish would deduct nothing).
    m5b, i5b = make_dish([('Cebolla', 1, 0, True), ('Tomate', 1, 0, True)])
    n_before = lines_on(t5)
    r, j = add(t5, m5b)
    check('5b all recipe lines optional and short -> 422 without can_serve_without',
          r.status_code == 422 and j.get('error') == 'OUT_OF_STOCK' and 'can_serve_without' not in j, str(j))
    r, j = add(t5, m5b, serve_without=list(i5b.values()))
    check('5b serve_without every recipe line -> 409, nothing added',
          r.status_code == 409 and j.get('error') == 'SERVE_WITHOUT_STALE' and lines_on(t5) == n_before,
          f'{r.status_code} {j}')
    j = stock_check()
    check('5b stock-check: blocked, and no "Hoy sin" for it',
          m5b in j['blocked_items'] and m5b not in j.get('serve_without', {}),
          str(j.get('serve_without', {}).get(m5b)))

    # 5c (item 2) close-time cost fallback (a line without sale-cost rows)
    # prices the recipe WITHOUT the omitted ingredients.
    m5c, i5c = make_dish([('Pan', 1, 10, False), ('Cebolla', 1, 0, True)])
    set_cost(i5c['Pan'], 1000)
    set_cost(i5c['Cebolla'], 300)
    t5c = open_ticket()
    ln5c = make_line(t5c, m5c, 2, [{'inventory_item_id': i5c['Cebolla'], 'name': 'Cebolla'}])
    ln5c.status = 'SENT'
    db.session.flush()
    _T.query.get(t5c).recalculate_totals()
    db.session.commit()
    ln5c_id = ln5c.id
    r = close(t5c)
    check('5c ticket closes', r.status_code == 200, f'{r.status_code} {(r.get_json() or {})}')
    check('5c fallback cost skips the omitted onion: 2 x 1000',
          snapshot(ln5c_id) == 2000, f'got {snapshot(ln5c_id)}')

    # 5d (item 2) served-without line added over HTTP, then closed: snapshot =
    # its sale-cost rows = recipe cost without the omitted ingredient.
    m5d, i5d = make_dish([('Pan', 1, 10, False), ('Cebolla', 1, 0, True)])
    set_cost(i5d['Pan'], 1000)
    set_cost(i5d['Cebolla'], 300)
    t5d = open_ticket()
    r, j = add(t5d, m5d, serve_without=[i5d['Cebolla']])
    ln5d = j.get('id')
    r = close(t5d)
    check('5d close -> 200', r.status_code == 200, f'{r.status_code} {(r.get_json() or {})}')
    check('5d snapshot excludes onion and equals the sale-cost rows',
          snapshot(ln5d) == 1000 == sic_sum(ln5d), f'snapshot {snapshot(ln5d)} sic {sic_sum(ln5d)}')

    # 5e (item 2) HTTP chain: add 2 served without -> move 1 -> void one -> close.
    mgr = _U.query.filter_by(role='MANAGER', is_active=True).first()
    PIN = '7391'
    mgr.set_pin(PIN)
    db.session.commit()
    m5e, i5e = make_dish([('Pan', 1, 10, False), ('Cebolla', 1, 0, True)])
    set_cost(i5e['Pan'], 1000)
    set_cost(i5e['Cebolla'], 300)
    on5e = i5e['Cebolla']
    src5, dst5 = open_ticket(), open_ticket()
    r, j = add(src5, m5e, quantity=2, serve_without=[on5e])
    ln5e = j.get('id')
    check('5e add 2 served without -> 201', r.status_code == 201, f'{r.status_code} {j}')
    r = client.post(f'/api/v1/tickets/{src5}/move-items', headers=H,
                    json={'items': [{'id': ln5e, 'quantity': 1}], 'target_ticket_id': dst5})
    db.session.expire_all()
    moved = scalar("SELECT id FROM ticket_line_items WHERE ticket_id=:t", t=dst5)
    check('5e partial move -> 200, new line keeps omitted_items',
          r.status_code == 200 and on5e in (scalar("SELECT omitted_items::text FROM ticket_line_items WHERE id=:l",
                                                  l=moved) or ''),
          f'{r.status_code} {(r.get_json() or {})}')
    r = client.delete(f'/api/v1/tickets/{src5}/items/{ln5e}', headers=H,
                      json={'pin': PIN, 'reason': 'Error de captura', 'disposition': 'RETURNED'})
    check('5e void the source line -> 200', r.status_code == 200, f'{r.status_code} {(r.get_json() or {})}')
    r = close(dst5)
    check('5e close the target -> 200', r.status_code == 200, f'{r.status_code} {(r.get_json() or {})}')
    check('5e moved line snapshot excludes onion and equals its sale-cost rows',
          snapshot(moved) == 1000 == sic_sum(moved), f'snapshot {snapshot(moved)} sic {sic_sum(moved)}')
    check('5e omitted onion never got a movement, stock unchanged',
          scalar("SELECT count(*) FROM inventory_movements WHERE inventory_item_id=:i", i=on5e) == 0
          and stock(on5e) == 0)
    check('5e bun: 2 sold, 1 returned by the void -> 9', stock(i5e['Pan']) == 9, str(stock(i5e['Pan'])))

    # 5f (item 4) names in alphabetical order, case-insensitive, everywhere:
    # offer, kitchen note and the menu's "Hoy sin".
    m5f, i5f = make_dish([('Pan', 1, 10, False), ('Tomate', 1, 0, True), ('cebolla', 1, 0, True)])
    cb, tm = inv_name(i5f['cebolla']), inv_name(i5f['Tomate'])
    t5f = open_ticket()
    r, j = add(t5f, m5f)
    check('5f offer lists names case-insensitively sorted',
          [c.get('name') for c in j.get('can_serve_without') or []] == [cb, tm], str(j.get('can_serve_without')))
    r, j = add(t5f, m5f, serve_without=[i5f['Tomate'], i5f['cebolla']])
    check('5f kitchen note in the same order whatever the request order',
          j.get('notes') == f'sin {cb.lower()}, sin {tm.lower()}', repr(j.get('notes')))
    hoy_sin = stock_check().get('serve_without', {}).get(m5f)
    check('5f stock-check "Hoy sin" in the same order', hoy_sin == [cb, tm], str(hoy_sin))

    # 5g (item 5) can_omit must be a JSON boolean.
    before = scalar("SELECT can_omit FROM insumos_base WHERE menu_item_id=:m AND inventory_item_id=:i", m=MI, i=INV)
    for bad in ('false', 'true', 1, 0, None):
        r, j = post(can_omit=bad)
        check(f'5g can_omit={bad!r} -> 422 VALIDATION', r.status_code == 422 and j.get('error') == 'VALIDATION',
              f'{r.status_code} {j}')
    db.session.expire_all()
    check('5g refused saves left can_omit unchanged',
          scalar("SELECT can_omit FROM insumos_base WHERE menu_item_id=:m AND inventory_item_id=:i",
                 m=MI, i=INV) is before)

    # 5h (item 6) recipe qty 2 x line quantity 2 = 4 needed, stock 3 -> asked
    # with available 3; the resend leaves it out and stock stays 3.
    m5h, i5h = make_dish([('Pan', 1, 10, False), ('Cebolla', 2, 3, True)])
    on5h = i5h['Cebolla']
    r, j = add(t5f, m5h, quantity=2)
    csw = j.get('can_serve_without') or []
    check('5h 2 x 2 with stock 3 -> 422 offered with available 3',
          r.status_code == 422 and [c.get('inventory_item_id') for c in csw] == [on5h]
          and csw[0].get('available') == 3, str(j))
    r, j = add(t5f, m5h, quantity=2, serve_without=[on5h])
    check('5h resend -> 201, onion stays 3, bun -2',
          r.status_code == 201 and stock(on5h) == 3 and stock(i5h['Pan']) == 8
          and [o.get('inventory_item_id') for o in j.get('omitted_items') or []] == [on5h], f'{r.status_code} {j}')

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
