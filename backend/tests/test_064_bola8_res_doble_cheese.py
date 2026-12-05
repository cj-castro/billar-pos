"""Migration 064 (Bola 8: Hamburguesa Res Doble deducts 1 Queso Amarillo)
against a SCRATCH database; passes on a fresh one (init-db + seed.py +
migrations).

On a fresh install 064 has already run as a no-op (the venue is not Bola 8).
This test re-runs it (deleting its schema_migrations row) three times:
  1. another venue          -> changes nothing;
  2. venue 'Bola 8 Pool Club' -> the recipe gets 1 slice, with an audit row;
  3. again                  -> changes nothing (idempotent).
It restores the venue name at the end.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Run:  python -m tests.test_064_bola8_res_doble_cheese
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

    def audits():
        return scalar("SELECT count(*) FROM audit_log WHERE reason LIKE '064%'")

    def cheese_rows():
        return db.session.execute(text("""
            SELECT ib.quantity, ib.deduction_unit_key FROM insumos_base ib
              JOIN menu_items mi ON mi.id = ib.menu_item_id
              JOIN inventory_items ii ON ii.id = ib.inventory_item_id
             WHERE mi.name = 'Hamburguesa Res Doble' AND ii.name = 'Queso Amarillo'""")).fetchall()

    def rerun_064():
        db.session.commit()
        db.session.execute(text("DELETE FROM schema_migrations WHERE version = '064'"))
        db.session.commit()
        applied, _skipped, failures = apply_migrations(only='064')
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
    check('0a. on a fresh install 064 is recorded and changed nothing',
          scalar("SELECT count(*) FROM schema_migrations WHERE version = '064'") == 1 and audits() == 0,
          f'audits={audits()}')

    # The cheese (by the slice) and the burger, as the bar has them.
    if scalar("SELECT count(*) FROM inventory_items WHERE name = 'Queso Amarillo' AND is_active") == 0:
        r = client.post('/api/v1/inventory', headers=HA, json={
            'name': 'Queso Amarillo', 'base_unit_key': 'pieza', 'category': 'food'})
        check('0b. setup: Queso Amarillo by the slice', r.status_code == 201, f'{r.status_code} {r.get_json()}')
    if scalar("SELECT count(*) FROM menu_items WHERE name = 'Hamburguesa Res Doble' AND is_active") == 0:
        cat = scalar("SELECT id FROM menu_categories ORDER BY id LIMIT 1")
        r = client.post('/api/v1/menu/items', headers=HA,
                        json={'category_id': cat, 'name': 'Hamburguesa Res Doble', 'price_cents': 18900})
        check('0c. setup: menu item Hamburguesa Res Doble', r.status_code in (200, 201), f'{r.status_code}')
    check('0d. setup: the recipe has no cheese yet', cheese_rows() == [], f'{cheese_rows()}')

    # 1. Another venue: nothing happens.
    set_venue('Otro Billar')
    ok, fails = rerun_064()
    check('1a. venue "Otro Billar": 064 runs and changes nothing',
          ok and audits() == 0 and cheese_rows() == [], f'{fails} audits={audits()} rows={cheese_rows()}')

    # 2. Bola 8: one slice, in the cheese's own unit.
    set_venue('Bola 8 Pool Club')
    ok, fails = rerun_064()
    rows = cheese_rows()
    check('2a. venue "Bola 8 Pool Club": Res Doble deducts 1 Queso Amarillo (pieza)',
          ok and len(rows) == 1 and Decimal(rows[0][0]) == 1 and rows[0][1] == 'pieza', f'{fails} rows={rows}')
    check('2b. ... with one audit row (RECIPE_UPDATED)',
          audits() == 1 and scalar("SELECT action FROM audit_log WHERE reason LIKE '064%'") == 'RECIPE_UPDATED',
          f'audits={audits()}')

    # 3. Again: nothing changes.
    ok, fails = rerun_064()
    check('3a. a second run changes nothing (still 1 row, no new audit row)',
          ok and len(cheese_rows()) == 1 and audits() == 1, f'{fails} rows={cheese_rows()} audits={audits()}')

    set_venue(venue0)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
