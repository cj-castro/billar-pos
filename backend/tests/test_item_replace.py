"""Deleting an inventory item that is still used: refuse, or move its uses to a
replacement first (existing item or a new copy).

Before: the 🗑️ delete dropped the item from every recipe silently, so the
dishes kept selling without deducting it (Papas Francesa, Dec 2026).

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Passes on a fresh one (init-db + seed.py + migrations).
Run:  python -m tests.test_item_replace
"""
import os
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
from app.models.inventory import InsumoBase, InventoryItem, ModifierInventoryRule  # noqa: E402
from app.models.menu import Modifier, ModifierGroup  # noqa: E402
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


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    def user(role):
        u = User.query.filter_by(role=role, is_active=True).first()
        if u is None:
            u = User(username=f'rep_{role.lower()}_{uuid.uuid4().hex[:6]}', name=f'Rep {role}',
                     role=role, password_hash='x')
            db.session.add(u)
            db.session.commit()
        return u

    def tok(u):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': u.role, 'name': u.name})}

    HA, HM = tok(user('ADMIN')), tok(user('MANAGER'))
    tag = uuid.uuid4().hex[:6]
    cat = db.session.execute(text("SELECT id FROM menu_categories ORDER BY id LIMIT 1")).scalar()

    def get(item_id):
        db.session.expire_all()
        return db.session.get(InventoryItem, item_id)

    def new_item(name, unit='pieza', **kw):
        r = client.post('/api/v1/inventory', headers=HA,
                        json={'name': f'{name} {tag}', 'base_unit_key': unit, 'category': 'food', **kw})
        assert r.status_code == 201, r.get_json()
        return r.get_json()['id']

    def new_dish(name, active=True):
        r = client.post('/api/v1/menu/items', headers=HA,
                        json={'category_id': cat, 'name': f'{name} {tag}', 'price_cents': 9900})
        mid = r.get_json()['id']
        if not active:
            db.session.execute(text("UPDATE menu_items SET is_active = false WHERE id = :i"), {'i': mid})
            db.session.commit()
        return mid

    def recipe(dish, item_id, qty):
        r = client.post('/api/v1/inventory/insumos-base', headers=HA,
                        json={'menu_item_id': dish, 'inventory_item_id': item_id, 'quantity': qty})
        assert r.status_code in (200, 201), r.get_json()

    def lines(item_id):
        db.session.expire_all()
        return {ib.menu_item_id: Decimal(ib.quantity) for ib in InsumoBase.query.filter_by(inventory_item_id=item_id)}

    def rules(item_id):
        db.session.expire_all()
        return {r.modifier_id: Decimal(r.quantity) for r in ModifierInventoryRule.query.filter_by(inventory_item_id=item_id)}

    def audits(action, entity):
        return db.session.execute(text("SELECT count(*) FROM audit_log WHERE action = :a AND entity_id = :e"),
                                  {'a': action, 'e': entity}).scalar()

    # Cheese used by two active dishes and a modifier; another cheese; salsa in ml.
    cheese = new_item('Queso viejo')
    cheese2 = new_item('Queso nuevo')
    salsa = new_item('Salsa ml', unit='ml')
    burger, double = new_dish('Burger'), new_dish('Burger doble')
    recipe(burger, cheese, 1)
    recipe(double, cheese, 2)
    grp = ModifierGroup(name=f'Extras {tag}')
    db.session.add(grp)
    db.session.flush()
    mod = Modifier(modifier_group_id=grp.id, name=f'Queso extra {tag}')
    db.session.add(mod)
    db.session.flush()
    db.session.add(ModifierInventoryRule(modifier_id=mod.id, inventory_item_id=cheese, quantity=1))
    db.session.commit()

    # 1. Protect: the delete is refused and nothing changes.
    r = client.delete(f'/api/v1/inventory/{cheese}', headers=HA)
    j = r.get_json() or {}
    check('1a. deleting an item used by 2 dishes and a modifier is refused (409 ITEM_IN_USE)',
          r.status_code == 409 and j.get('error') == 'ITEM_IN_USE', f'{r.status_code} {j.get("error")}')
    check('1b. ... the answer names the dishes and the modifier',
          {x['name'] for x in j.get('recipes', [])} == {f'Burger {tag}', f'Burger doble {tag}'}
          and [m['name'] for m in j.get('modifiers', [])] == [f'Queso extra {tag}']
          and f'Burger {tag}' in j.get('message', ''), j.get('message', ''))
    check('1c. ... the item stays active with its 2 recipe lines and its modifier rule',
          get(cheese).is_active and lines(cheese) == {burger: 1, double: 2} and rules(cheese) == {mod.id: 1})

    # 2. Usage endpoint: owner only; candidates have the same unit.
    r = client.get(f'/api/v1/inventory/{cheese}/usage', headers=HM)
    check('2a. a manager cannot ask what uses an item (403)', r.status_code == 403, f'{r.status_code}')
    r = client.get(f'/api/v1/inventory/{cheese}/usage', headers=HA)
    j = r.get_json() or {}
    ids = {c['id'] for c in j.get('candidates', [])}
    check('2b. usage: in use, 2 dishes, 1 modifier; candidates include Queso nuevo, not the ml salsa or itself',
          r.status_code == 200 and j.get('in_use') is True and len(j.get('recipes', [])) == 2
          and cheese2 in ids and salsa not in ids and cheese not in ids, f'{r.status_code} {len(ids)}')

    # 3. A replacement in another unit is refused.
    r = client.delete(f'/api/v1/inventory/{cheese}?replacement_id={salsa}', headers=HA)
    check('3a. a replacement counted in ml for an item counted by the piece is refused, nothing moves',
          r.status_code == 409 and (r.get_json() or {}).get('error') == 'BAD_REPLACEMENT'
          and lines(cheese) == {burger: 1, double: 2} and get(cheese).is_active, f'{r.status_code} {r.get_json()}')

    # 4. A dish that already uses the replacement: refused, the owner decides by hand.
    third = new_dish('Burger triple')
    recipe(third, cheese, 1)
    recipe(third, cheese2, 1)
    r = client.delete(f'/api/v1/inventory/{cheese}?replacement_id={cheese2}', headers=HA)
    j = r.get_json() or {}
    check('4a. a dish that already uses the replacement: refused (REPLACEMENT_CONFLICT) and named',
          r.status_code == 409 and j.get('error') == 'REPLACEMENT_CONFLICT' and f'Burger triple {tag}' in j.get('message', ''),
          f'{r.status_code} {j}')
    check('4b. ... nothing moved', len(lines(cheese)) == 3 and lines(cheese2) == {third: 1} and get(cheese).is_active)
    client.delete(f'/api/v1/inventory/insumos-base/'
                  f'{InsumoBase.query.filter_by(menu_item_id=third, inventory_item_id=cheese).first().id}', headers=HA)

    # 5. Move to an existing item.
    r = client.delete(f'/api/v1/inventory/{cheese}?replacement_id={cheese2}', headers=HA)
    j = r.get_json() or {}
    check('5a. with a replacement the delete succeeds', r.status_code == 200 and j.get('ok') is True, f'{r.status_code} {j}')
    check('5b. both dishes now deduct Queso nuevo with the same quantities (1 and 2)',
          lines(cheese2) == {burger: 1, double: 2, third: 1} and lines(cheese) == {}, f'{lines(cheese2)}')
    check('5c. the modifier now deducts Queso nuevo', rules(cheese2) == {mod.id: 1} and rules(cheese) == {})
    check('5d. the old item is gone (never sold: deleted) and the move is audited',
          get(cheese) is None and audits('INVENTORY_ITEM_REPLACED', cheese) == 1)

    # 6. A raw bag with packs, replaced by another bag: the packs follow.
    bag = new_item('Bolsa vieja', unit='gramo')
    bag2 = new_item('Bolsa nueva', unit='gramo')
    pack = new_item('Paquete 150')
    r = client.patch(f'/api/v1/inventory/{pack}', headers=HA, json={'portion_source_id': bag, 'portion_size': 150})
    assert r.status_code == 200, r.get_json()
    r = client.delete(f'/api/v1/inventory/{bag}', headers=HA)
    check('6a. deleting a bag that packs are cut from is refused and names the pack',
          r.status_code == 409 and [p['name'] for p in (r.get_json() or {}).get('packs', [])] == [f'Paquete 150 {tag}'],
          f'{r.status_code} {r.get_json()}')
    r = client.delete(f'/api/v1/inventory/{bag}?replacement_id={bag2}', headers=HA)
    p = get(pack)
    check('6b. with the new bag as replacement, the pack is cut from it (150 g kept)',
          r.status_code == 200 and p.portion_source_id == bag2 and Decimal(p.portion_size) == 150,
          f'{r.status_code} {p.portion_source_id} {p.portion_size}')

    # 7. The replacement does not exist yet: create it from the old one.
    recipe(burger, pack, 1)
    db.session.execute(text("UPDATE inventory_items SET unit_cost_cents = 913.0435 WHERE id = :i"), {'i': pack})
    db.session.execute(text("SELECT fn_count_adjustment(:i, 12, :u, 'test')"), {'i': pack, 'u': user('ADMIN').id})
    db.session.commit()
    r = client.delete(f'/api/v1/inventory/{pack}?replacement_name=Paquete%20150%20{tag}', headers=HA)
    check('7a. a new name equal to an existing one is refused (DUPLICATE_NAME), nothing changes',
          r.status_code == 409 and (r.get_json() or {}).get('error') == 'DUPLICATE_NAME'
          and get(pack).is_active and lines(pack) == {burger: 1}, f'{r.status_code} {r.get_json()}')
    r = client.delete(f'/api/v1/inventory/{pack}?replacement_name=Paquete%20nuevo%20{tag}', headers=HA)
    j = r.get_json() or {}
    newp = InventoryItem.query.filter_by(name=f'Paquete nuevo {tag}').first()
    check('7b. with a new name: the product is created and the old one retired (it had stock history)',
          r.status_code == 200 and j.get('soft_deleted') is True and newp is not None and not get(pack).is_active,
          f'{r.status_code} {j}')
    check('7c. the new product: same unit, cost and pack link (150 g of the new bag), no stock',
          newp is not None and newp.base_unit_key == 'paquete' and newp.portion_source_id == bag2
          and Decimal(newp.portion_size) == 150 and Decimal(newp.unit_cost_cents) == Decimal('913.0435')
          and Decimal(newp.stock_quantity) == 0,
          f'{newp and (newp.base_unit_key, newp.portion_source_id, newp.portion_size, newp.unit_cost_cents, newp.stock_quantity)}')
    check('7d. the burger now deducts the new pack', newp is not None and lines(newp.id) == {burger: 1} and lines(pack) == {})

    # 8. Not used by an active dish: deletes as before.
    lone = new_item('Suelto')
    retired_dish = new_dish('Platillo retirado', active=False)
    recipe(retired_dish, lone, 1)
    r = client.delete(f'/api/v1/inventory/{lone}', headers=HA)
    check('8a. an item used only by an inactive dish deletes as before', r.status_code == 200 and get(lone) is None,
          f'{r.status_code} {r.get_json()}')

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
