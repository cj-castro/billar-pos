"""Weekly team bonus ("Meta de la semana").

The staff see how the week's sales compare with the owner's goal. Sales are the
same figure as the daily email's "Ingresos Netos": the sum of total_cents of
CLOSED tickets (tips excluded). Tips are reported on their own and never count
toward the bonus. All money is integer cents.

Every amount comes from owner settings (team_bonus.*); nothing is hard-coded.
"""
from datetime import date, timedelta

from sqlalchemy import text

from app.extensions import db
from app.services import settings_svc, venue_svc

GOAL_KEY = 'team_bonus.goal_cents'
RATE_KEY = 'team_bonus.rate_bp'
STAFF_KEY = 'team_bonus.staff_count'
START_KEY = 'team_bonus.start_date'
RUNNER_KEY = 'team_bonus.runner'
ENABLED_KEY = 'team_bonus.enabled'   # owner's show/hide switch, off by default

RUNNERS = ('horse', 'car')


def week_of(d: date) -> tuple[date, date]:
    """Monday and Sunday (business days) of the week holding business day `d`."""
    monday = d - timedelta(days=d.weekday())
    return monday, monday + timedelta(days=6)


def compute_bonus(sales_cents: int, goal_cents: int, rate_bp: int, staff_count: int) -> tuple[int, int]:
    """(team bonus, per person) in cents, both rounded down to the cent."""
    if goal_cents <= 0 or rate_bp <= 0:
        return 0, 0
    over = max(0, int(sales_cents) - int(goal_cents))
    bonus = over * int(rate_bp) // 10_000
    per = bonus // staff_count if staff_count > 0 else 0
    return bonus, per


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value.strip()) if value and value.strip() else None
    except ValueError:
        return None


def enabled() -> bool:
    return settings_svc.get_bool(ENABLED_KEY, False)


def week_status(today: date | None = None) -> dict:
    """Everything the race screen needs for the week holding `today`.

    While the owner keeps the screen hidden, only {'enabled': False} is returned:
    the figures are not shown to anyone through this endpoint.
    """
    if not enabled():
        return {'enabled': False}
    today = today or venue_svc.business_today()
    monday, sunday = week_of(today)
    start = venue_svc.business_day_start(monday)
    end = venue_svc.business_day_start(monday + timedelta(days=7))

    row = db.session.execute(text("""
        SELECT COALESCE(SUM(total_cents), 0) AS sales_cents,
               COALESCE(SUM(tip_cents),   0) AS tips_cents,
               COUNT(*)                      AS tickets
          FROM tickets
         WHERE status = 'CLOSED' AND closed_at >= :f AND closed_at < :t
    """), {'f': start, 't': end}).mappings().one()
    sales, tips = int(row['sales_cents']), int(row['tips_cents'])

    goal = max(0, settings_svc.get_int(GOAL_KEY, 0))
    rate = max(0, settings_svc.get_int(RATE_KEY, 0))
    staff = max(0, settings_svc.get_int(STAFF_KEY, 0))
    runner = settings_svc.get_str(RUNNER_KEY, 'horse').strip().lower()
    if runner not in RUNNERS:
        runner = 'horse'
    start_date = _parse_date(settings_svc.get_str(START_KEY, ''))

    bonus, per = compute_bonus(sales, goal, rate, staff)
    return {
        'enabled': True,
        'week_start': monday.isoformat(),
        'week_end': sunday.isoformat(),
        'configured': goal > 0,
        'sales_cents': sales,
        'tips_cents': tips,
        'tickets': int(row['tickets']),
        'goal_cents': goal,
        'rate_bp': rate,
        'staff_count': staff,
        'remaining_cents': max(0, goal - sales),
        'reached': goal > 0 and sales >= goal,
        'bonus_cents': bonus,
        'per_person_cents': per,
        'runner': runner,
        'start_date': start_date.isoformat() if start_date else None,
        # Before the first counting week the screen is shown as practice.
        'practice': bool(start_date and sunday < start_date),
    }
