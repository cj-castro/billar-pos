"""Portion packs only go UP by portioning their raw item -- like shots, which
only go up by opening a bottle. Against a SCRATCH database; passes on a fresh
one (init-db + seed.py + migrations).

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Run:  python -m tests.test_portion_pack_guard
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

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.inventory import InventoryItem  # noqa: E402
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
            u = User(username=f'guard_{role.lower()}_{uuid.uuid4().hex[:6]}', name=f'Guard {role}',
                     role=role, password_hash='x')
            db.session.add(u)
            db.session.commit()
        return u

    def tok(u):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': u.role, 'name': u.name})}

    HA, HM = tok(user('ADMIN')), tok(user('MANAGER'))

    def stock(item_id):
        db.session.expire_all()
        return Decimal(db.session.get(InventoryItem, item_id).stock_quantity)

    tag = uuid.uuid4().hex[:6]
    # A raw item by the kilo, bought by the 15 kg case, and a 700 g pack cut from it.
    r = client.post('/api/v1/inventory', headers=HA, json={
        'name': f'Crudo guard {tag}', 'base_unit_key': 'kilogramo', 'category': 'food',
        'purchase_unit_key': 'caja', 'purchase_pack_size': 15})
    raw_id = r.get_json()['id']
    r = client.post('/api/v1/inventory', headers=HA, json={
        'name': f'Paquete guard {tag}', 'base_unit_key': 'pieza', 'category': 'food'})
    pack_id = r.get_json()['id']
    r = client.patch(f'/api/v1/inventory/{pack_id}', headers=HA,
                     json={'portion_source_id': raw_id, 'portion_size': 700})
    check('0a. setup: a 700 g pack portioned from a raw item in kg', r.status_code == 200,
          f'{r.status_code} {r.get_json()}')
    client.post(f'/api/v1/inventory/{raw_id}/restock', headers=HA,
                json={'purchase_quantity': 1, 'unit_cost_per_purchase_unit_cents': 110000})
    r = client.post(f'/api/v1/inventory/{raw_id}/portion', headers=HA,
                    json={'raw_used': 15, 'outputs': [{'item_id': pack_id, 'packs': 20}]})
    check('0b. portioning 15 kg gives 20 packs (the only way packs come in)',
          r.status_code == 201 and stock(pack_id) == 20, f'{r.status_code} stock={stock(pack_id)}')

    # 1. Adding packs by hand is refused -- manager and owner alike.
    for who, h in (('manager', HM), ('owner', HA)):
        r = client.post(f'/api/v1/inventory/{pack_id}/adjust', headers=h,
                        json={'event_type': 'MANUAL_ADJUSTMENT', 'qty_delta': 5, 'reason': 'test'})
        j = r.get_json() or {}
        check(f'1a. {who}: a manual +5 on a pack is refused (PORTION_TO_ADD), stock stays 20',
              r.status_code == 422 and j.get('error') == 'PORTION_TO_ADD' and stock(pack_id) == 20,
              f'{r.status_code} {j}')
    check('1b. ... and the message points to Porcionar and the raw item',
          'Porcionar' in (j.get('message') or '') and f'Crudo guard {tag}' in (j.get('message') or ''),
          j.get('message', ''))

    # 2. A count may lower packs freely; raising them is owner-only (the escape hatch).
    r = client.post(f'/api/v1/inventory/{pack_id}/adjust', headers=HM,
                    json={'event_type': 'COUNT_ADJUSTMENT', 'counted_quantity': 25, 'reason': 'conteo'})
    check('2a. a manager count ABOVE the system (25 > 20) is refused',
          r.status_code == 422 and (r.get_json() or {}).get('error') == 'PORTION_TO_ADD' and stock(pack_id) == 20,
          f'{r.status_code} {r.get_json()}')
    r = client.post(f'/api/v1/inventory/{pack_id}/adjust', headers=HM,
                    json={'event_type': 'COUNT_ADJUSTMENT', 'counted_quantity': 18, 'reason': 'conteo'})
    check('2b. a manager count BELOW the system (18) is recorded', r.status_code == 200 and stock(pack_id) == 18,
          f'{r.status_code} stock={stock(pack_id)}')
    r = client.post(f'/api/v1/inventory/{pack_id}/adjust', headers=HA,
                    json={'event_type': 'COUNT_ADJUSTMENT', 'counted_quantity': 21, 'reason': 'conteo dueño'})
    check('2c. the owner may correct a count upwards (21)', r.status_code == 200 and stock(pack_id) == 21,
          f'{r.status_code} stock={stock(pack_id)}')

    # 3. Taking packs out is always allowed.
    r = client.post(f'/api/v1/inventory/{pack_id}/adjust', headers=HM,
                    json={'event_type': 'WASTE', 'waste_quantity': 1, 'reason': 'se cayó'})
    check('3a. waste of 1 pack is recorded', r.status_code == 200 and stock(pack_id) == 20,
          f'{r.status_code} stock={stock(pack_id)}')
    r = client.post(f'/api/v1/inventory/{pack_id}/adjust', headers=HM,
                    json={'event_type': 'MANUAL_ADJUSTMENT', 'qty_delta': -2, 'reason': 'test'})
    check('3b. a manual -2 is recorded', r.status_code == 200 and stock(pack_id) == 18,
          f'{r.status_code} stock={stock(pack_id)}')

    # 4. The raw item itself is not a pack: adding to it by hand still works.
    r = client.post(f'/api/v1/inventory/{raw_id}/adjust', headers=HM,
                    json={'event_type': 'MANUAL_ADJUSTMENT', 'qty_delta': 1, 'reason': 'test'})
    check('4a. a manual +1 kg on the raw item is still allowed', r.status_code == 200,
          f'{r.status_code} {r.get_json()}')

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
