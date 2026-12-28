"""Meta de la semana: GET /api/v1/team-bonus/week and the team_bonus.* settings.

Sales = SUM(total_cents) of CLOSED tickets in the business week (Mon-Sun, using
the venue's closing-hour cutoff), the same figure as the daily email's
"Ingresos Netos". Tips are reported apart and never count toward the bonus.

COMMITS (and removes what it adds). Refuses to run unless DATABASE_URL names a
database containing "scratch". Run on a fresh scratch DB (init-db + seed +
migrations), e.g. via scripts/ci/run_backend_tests.sh.
"""
import os
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.setting import Setting  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import team_bonus_svc as tb  # noqa: E402
from app.services import venue_svc  # noqa: E402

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

KEYS = (tb.GOAL_KEY, tb.RATE_KEY, tb.STAFF_KEY, tb.START_KEY, tb.RUNNER_KEY, tb.ENABLED_KEY)
MONDAY = date(2020, 3, 2)          # a week no other test touches
made: list[str] = []

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()
    wtr = User.query.filter_by(role='WAITER', is_active=True).first()

    def tok(u, role):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': role, 'name': u.name})}
    HA, HM, HW = tok(adm, 'ADMIN'), tok(mgr, 'MANAGER'), tok(wtr, 'WAITER')

    saved = {k: (Setting.query.get(k).value if Setting.query.get(k) else None) for k in KEYS}

    def ticket(status, closed_at, total, tip):
        tid = str(uuid.uuid4())
        db.session.execute(text("""
            INSERT INTO tickets (id, status, opened_by, ticket_type, payment_type,
                                 total_cents, tip_cents, version, opened_at, closed_at)
            VALUES (:id, :st, :u, 'EXPRESS', 'CASH', :tot, :tip, 1, :ca, :closed)"""),
            {'id': tid, 'st': status, 'u': adm.id, 'tot': total, 'tip': tip,
             'ca': closed_at - timedelta(hours=1),
             'closed': closed_at if status == 'CLOSED' else None})
        made.append(tid)

    try:
        # ── 1. Pure maths ──────────────────────────────────────────────────
        check('1.1 below the goal: no bonus', tb.compute_bonus(90_000, 100_000, 300, 2) == (0, 0))
        check('1.2 at the goal: no bonus', tb.compute_bonus(100_000, 100_000, 300, 2) == (0, 0))
        check('1.3 above: rate on the excess, split, rounded down',
              tb.compute_bonus(100_101, 100_000, 300, 2) == (3, 1),
              str(tb.compute_bonus(100_101, 100_000, 300, 2)))
        check('1.4 no goal or no rate: no bonus',
              tb.compute_bonus(500_000, 0, 300, 2) == (0, 0) and tb.compute_bonus(500_000, 100, 0, 2) == (0, 0))
        check('1.5 zero staff: team bonus kept, per person 0',
              tb.compute_bonus(200_000, 100_000, 300, 0) == (3000, 0))
        check('1.6 week_of: Wednesday -> Mon..Sun',
              tb.week_of(MONDAY + timedelta(days=2)) == (MONDAY, MONDAY + timedelta(days=6)))

        # ── 2. Week totals ────────────────────────────────────────────────
        start = venue_svc.business_day_start(MONDAY)
        end = venue_svc.business_day_start(MONDAY + timedelta(days=7))
        ticket('CLOSED', start + timedelta(hours=10), 60_000, 5_000)          # Monday
        ticket('CLOSED', end - timedelta(minutes=1), 50_000, 4_000)            # Sunday, after midnight
        ticket('CLOSED', start - timedelta(minutes=1), 99_999, 9_999)          # previous week
        ticket('CLOSED', end, 88_888, 8_888)                                    # next week
        ticket('VOID',   start + timedelta(hours=11), 77_777, 0)               # voided
        ticket('OPEN',   start + timedelta(hours=12), 66_666, 0)               # still open
        db.session.commit()

        for k in KEYS:
            row = Setting.query.get(k)
            if row:
                db.session.delete(row)
        db.session.commit()

        w = tb.week_status(MONDAY + timedelta(days=3))
        check('2.0 hidden by default: nothing but enabled=false', w == {'enabled': False}, str(w))
        db.session.add(Setting(key=tb.ENABLED_KEY, value='on'))
        db.session.commit()

        w = tb.week_status(MONDAY + timedelta(days=3))
        check('2.1 sales = closed tickets inside the business week only',
              w['sales_cents'] == 110_000 and w['tickets'] == 2, f"{w['sales_cents']} {w['tickets']}")
        check('2.2 tips apart, not in sales', w['tips_cents'] == 9_000, str(w['tips_cents']))
        check('2.3 no goal set: not configured, no bonus, horse by default',
              w['configured'] is False and w['bonus_cents'] == 0 and w['runner'] == 'horse'
              and w['practice'] is False, str(w))
        check('2.4 week dates', w['week_start'] == '2020-03-02' and w['week_end'] == '2020-03-08')

        # ── 3. Settings through the API ───────────────────────────────────
        def put(k, v, h=HA):
            return client.put(f'/api/v1/settings/{k}', headers=h, json={'value': v}).status_code
        check('3.1 owner sets goal, rate, staff, runner, start',
              [put(tb.GOAL_KEY, '100000'), put(tb.RATE_KEY, '300'), put(tb.STAFF_KEY, '2'),
               put(tb.RUNNER_KEY, 'Car'), put(tb.START_KEY, '2020-03-09')] == [200] * 5)
        check('3.2 manager cannot change the goal', put(tb.GOAL_KEY, '1', HM) == 403)
        check('3.3 bad values refused',
              [put(tb.RATE_KEY, '20000'), put(tb.RUNNER_KEY, 'bike'), put(tb.START_KEY, 'lunes'),
               put(tb.GOAL_KEY, 'mucho')] == [422] * 4)

        w = tb.week_status(MONDAY + timedelta(days=3))
        check('3.4 bonus from settings', w['configured'] and w['reached'] and w['bonus_cents'] == 300
              and w['per_person_cents'] == 150 and w['remaining_cents'] == 0, str(w))
        check('3.5 runner normalised, practice before start date',
              w['runner'] == 'car' and w['practice'] is True and w['start_date'] == '2020-03-09', str(w))
        put(tb.START_KEY, '2020-03-02')
        check('3.6 not practice from the start week', tb.week_status(MONDAY)['practice'] is False)

        # ── 4. Endpoint ───────────────────────────────────────────────────
        r = client.get('/api/v1/team-bonus/week', headers=HW)
        body = r.get_json() or {}
        check('4.1 any staff role can read it', r.status_code == 200 and 'sales_cents' in body, str(r.status_code))
        check('4.2 no costs, cash or margins in the answer',
              not any(k for k in body if any(w_ in k for w_ in ('cost', 'cash', 'margin', 'profit'))),
              str(sorted(body)))
        check('4.4 manager cannot show or hide it', put(tb.ENABLED_KEY, 'off', HM) == 403)
        check('4.5 owner hides it: endpoint gives no figures',
              put(tb.ENABLED_KEY, 'no') == 200
              and (client.get('/api/v1/team-bonus/week', headers=HW).get_json() or {}) == {'enabled': False}
              and Setting.query.get(tb.ENABLED_KEY).value == 'off')
        check('4.3 login required', client.get('/api/v1/team-bonus/week').status_code == 401)
    finally:
        db.session.rollback()
        if made:
            db.session.execute(text("DELETE FROM tickets WHERE id = ANY(:ids)"), {'ids': made})
        for k, v in saved.items():
            row = Setting.query.get(k)
            if v is None:
                if row:
                    db.session.delete(row)
            else:
                (row or db.session.merge(Setting(key=k))).value = v
        db.session.commit()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
