"""Migration 063 (Bola 8 costs and portions) against a SCRATCH database; passes
on a fresh one (init-db + seed.py + migrations).

On a fresh install 063 has already run as a no-op (the venue is not Bola 8).
This test re-runs it (deleting its schema_migrations row) three times:
  1. another venue          -> changes nothing;
  2. venue 'Bola 8 Pool Club' with a few Bola 8 products -> costs, case unit,
     shot cost from the bottle, bag item + 150 g pack link, recipe, and the
     fries stock converted from 300 g orders to 150 g packs (x2);
  3. again                  -> changes nothing (idempotent).
It restores the venue name at the end.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Run:  python -m tests.test_063_bola8_migration
"""
import os
import sys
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
from app.migrations_runner import apply_migrations  # noqa: E402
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


def scalar(sql, **kw):
    return db.session.execute(text(sql), kw).scalar()


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    HA = {'Authorization': 'Bearer ' + create_access_token(
        identity=adm.id, additional_claims={'role': 'ADMIN', 'name': adm.name})}

    def item(name):
        db.session.expire_all()
        return InventoryItem.query.filter_by(name=name, is_active=True).first()

    def audits():
        return scalar("SELECT count(*) FROM audit_log WHERE reason LIKE '063%'")

    def rerun_063():
        db.session.commit()
        db.session.execute(text("DELETE FROM schema_migrations WHERE version = '063'"))
        db.session.commit()
        applied, _skipped, failures = apply_migrations(only='063')
        db.session.expire_all()
        return applied == 1 and not failures, failures

    def set_venue(value):
        if value is None:
            db.session.execute(text("DELETE FROM settings WHERE key = 'venue.name'"))
        else:
            db.session.execute(text("""INSERT INTO settings (key, value) VALUES ('venue.name', :v)
                                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"""), {'v': value})
        db.session.commit()

    venue0 = scalar("SELECT value FROM settings WHERE key = 'venue.name'")
    check('0a. on a fresh install 063 is recorded and changed nothing',
          scalar("SELECT count(*) FROM schema_migrations WHERE version = '063'") == 1 and audits() == 0,
          f'audits={audits()}')

    # A few Bola 8 products, in the state the bar had them on 30 Nov.
    r = client.post('/api/v1/inventory', headers=HA, json={
        'name': 'Tecate', 'base_unit_key': 'botella', 'category': 'beer',
        'purchase_unit_key': 'caja', 'purchase_pack_size': 20})
    check('0b. setup: Tecate', r.status_code == 201, f'{r.status_code} {r.get_json()}')
    db.session.execute(text("UPDATE inventory_items SET unit_cost_cents = 7523 WHERE name = 'Tecate'"))
    r = client.post('/api/v1/inventory', headers=HA, json={
        'name': 'Tequila Blanco Bottle', 'base_unit_key': 'botella', 'category': 'spirit',
        'item_type': 'BOTTLE', 'bottle_ml': 750, 'pour_ml': 50})
    check('0c. setup: a 750 ml tequila bottle with its shots', r.status_code == 201, f'{r.status_code} {r.get_json()}')
    shot_id = item('Tequila Blanco Bottle').yields_item_id
    r = client.post('/api/v1/inventory', headers=HA, json={
        'name': 'Papas Francesa', 'base_unit_key': 'pieza', 'category': 'food'})
    check('0d. setup: Papas Francesa served by the piece', r.status_code == 201, f'{r.status_code} {r.get_json()}')
    cat = scalar("SELECT id FROM menu_categories ORDER BY id LIMIT 1")
    r = client.post('/api/v1/menu/items', headers=HA, json={'category_id': cat, 'name': 'Papas Francesa', 'price_cents': 7900})
    check('0e. setup: menu item Papas Francesa', r.status_code in (200, 201), f'{r.status_code}')
    # 10 orders of fries in stock, through the ledger like a real count.
    db.session.execute(text("SELECT fn_count_adjustment(:i, 10, :u, 'test 063')"),
                       {'i': item('Papas Francesa').id, 'u': adm.id})
    db.session.commit()
    viol0 = scalar("SELECT count(*) FROM ledger_violations")

    # 1. Another venue: nothing happens.
    set_venue('Otro Billar')
    ok, fails = rerun_063()
    check('1a. venue "Otro Billar": 063 runs and changes nothing',
          ok and audits() == 0 and Decimal(item('Tecate').unit_cost_cents) == 7523
          and item('Papas Francesa').portion_source_id is None, f'{fails} audits={audits()}')

    # 2. Bola 8.
    set_venue('Bola 8 Pool Club')
    ok, fails = rerun_063()
    check('2a. venue "Bola 8 Pool Club": 063 applies', ok and audits() > 0, f'{fails} audits={audits()}')
    t = item('Tecate')
    check('2b. Tecate: caja x20 at $277 -> $13.85 per bottle, Reabastecer pre-fills $277',
          Decimal(t.unit_cost_cents) == Decimal('1385') and t.purchase_unit_key == 'caja'
          and Decimal(t.purchase_pack_size) == 20 and t.purchase_cost_cents == 27700,
          f'{t.unit_cost_cents} {t.purchase_unit_key} x{t.purchase_pack_size} {t.purchase_cost_cents}')
    shot = db.session.get(InventoryItem, shot_id)
    check('2c. tequila bottle $293; its shots follow at $293 / 750 ml',
          Decimal(item('Tequila Blanco Bottle').unit_cost_cents) == 29300
          and Decimal(shot.unit_cost_cents) == Decimal('39.0667'), f'shot={shot.unit_cost_cents}')
    bag = item('Papa 1/4 lisa (bolsa)')
    p = item('Papas Francesa')
    check('2d. bag item created: grams, bought by the paquete of 2,300 g at $140',
          bag is not None and bag.base_unit_key == 'gramo' and bag.purchase_unit_key == 'paquete'
          and Decimal(bag.purchase_pack_size) == 2300 and bag.purchase_cost_cents == 14000,
          f'{bag and (bag.base_unit_key, bag.purchase_unit_key, bag.purchase_pack_size, bag.purchase_cost_cents)}')
    check('2e. Papas Francesa is a 150 g pack of the bag, $9.13 per pack',
          bag is not None and p.portion_source_id == bag.id and Decimal(p.portion_size) == 150
          and p.base_unit_key == 'paquete' and p.stock_nature == 'PORTION'
          and Decimal(p.unit_cost_cents) == Decimal('913.0435'),
          f'{p.portion_source_id} {p.portion_size} {p.base_unit_key} {p.stock_nature} {p.unit_cost_cents}')
    qty = scalar("""SELECT ib.quantity FROM insumos_base ib JOIN menu_items mi ON mi.id = ib.menu_item_id
                    WHERE mi.name = 'Papas Francesa' AND ib.inventory_item_id = :i""", i=p.id)
    check('2f. an order of fries deducts 2 packs', qty is not None and Decimal(qty) == 2, f'{qty}')

    conv = db.session.execute(text("""SELECT quantity_delta, quantity_after FROM inventory_movements
                                     WHERE inventory_item_id = :i AND event_type = 'CONVERSION_IN'"""),
                              {'i': p.id}).fetchall()
    check('2g. 10 orders of 300 g became 20 packs of 150 g, recorded as one CONVERSION_IN (+10 -> 20)',
          Decimal(p.stock_quantity) == 20 and len(conv) == 1 and Decimal(conv[0][0]) == 10 and Decimal(conv[0][1]) == 20,
          f'stock={p.stock_quantity} moves={conv}')
    check('2h. no ledger violations', scalar("SELECT count(*) FROM ledger_violations") == viol0)

    # 3. Again: nothing changes.
    n = audits()
    ok, fails = rerun_063()
    check('3a. a second run changes nothing (no new audit rows, no second bag)',
          ok and audits() == n
          and scalar("SELECT count(*) FROM inventory_items WHERE name = 'Papa 1/4 lisa (bolsa)'") == 1
          and Decimal(item('Papas Francesa').stock_quantity) == 20,
          f'{fails} {n} -> {audits()}')

    set_venue(venue0)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
