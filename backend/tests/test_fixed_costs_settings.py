"""Fixed costs live in Configuración: new installs start empty and the owner is
reminded (GET /home pendientes.costos_fijos_pendientes) until one is entered.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Run on a fresh scratch DB (init-db + seed + migrations), e.g. via
scripts/ci/run_backend_tests.sh.
"""
import os
import sys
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


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    def count():
        db.session.rollback()
        return db.session.execute(text("SELECT count(*) FROM fixed_costs")).scalar()

    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()

    def tok(u, role):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': role, 'name': u.name})}
    HA, HM = tok(adm, 'ADMIN'), tok(mgr, 'MANAGER')

    def pend(headers=None):
        r = client.get('/api/v1/home', headers=headers or HA)
        return r.status_code, (r.get_json() or {}).get('pendientes') or {}

    check('1.1 fresh install has no fixed costs (no Bola 8 seed)', count() == 0, f"rows={count()}")

    s, p = pend()
    first = p.get('costos_fijos_pendientes')
    r = client.post('/api/v1/analytics/fixed-costs', headers=HA,
                    json={'concepto': 'Renta', 'mensual_cents': 500000})
    renta = (r.get_json() or {}).get('id')
    s2, p2 = pend()
    check('1.2 owner: pending while empty, cleared after a cost > $0',
          s == 200 and first is True and r.status_code == 201 and p2.get('costos_fijos_pendientes') is False,
          f"{s} {first} {r.status_code} {p2.get('costos_fijos_pendientes')}")

    r = client.put(f'/api/v1/analytics/fixed-costs/{renta}', headers=HA,
                   json={'mensual_cents': 500000, 'is_active': False})
    _, p3 = pend()
    check('1.3 a removed cost does not count', r.status_code == 200 and p3.get('costos_fijos_pendientes') is True,
          f"{r.status_code} {p3.get('costos_fijos_pendientes')}")

    r = client.post('/api/v1/analytics/fixed-costs', headers=HA,
                    json={'concepto': 'Agua', 'mensual_cents': 0})
    _, p4 = pend()
    check('1.4 a $0 cost alone keeps the reminder', r.status_code == 201 and p4.get('costos_fijos_pendientes') is True,
          f"{r.status_code} {p4.get('costos_fijos_pendientes')}")

    s5, p5 = pend(HM)
    check('1.5 a manager never gets the flag', s5 == 200 and 'costos_fijos_pendientes' not in p5, f"{s5} {sorted(p5)}")

    before = count()
    res = app.test_cli_runner().invoke(args=['init-db'])
    check('1.6 init-db again does not re-seed', res.exit_code == 0 and count() == before,
          f"exit={res.exit_code} rows {before}->{count()}")

    db.session.execute(text("DELETE FROM fixed_costs WHERE concepto IN ('Renta', 'Agua')"))
    db.session.commit()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
