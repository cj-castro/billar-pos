"""Report scheduler — runs as a separate Docker service.

  * daily sales report     every day at 08:00
  * purchase forecast      every Sunday at 10:00 (batch E3) — what to buy for
                           the coming week, by email (the Telegram bot sends
                           its own copy at the same time)
  * loyalty outbox         every 60 s — sends the queued frequenteasy calls
                           (consumir / liberar / confirm); does nothing while
                           loyalty is off
  * loyalty rewards check  at start, then hourly — saves frequenteasy's reward
                           list so new / renamed rewards reach the ribbon and
                           the daily email; does nothing while loyalty is off

Times are in the venue's timezone (Ajustes → Negocio, batch D1), read at start.
Set SCHEDULED_REPORTS=off to send no reports (e.g. a test or copy install that
must not email the owner); the loyalty outbox still runs, because a reward
consumed or given back at the bar must reach frequenteasy. Shares the
backend's DB settings but runs outside gunicorn so there is no interference
with the eventlet worker.
"""
import logging
import os
import sys
from datetime import datetime, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

logging.basicConfig(
    stream=sys.stdout,
    level=logging.INFO,
    format='%(asctime)s [scheduler] %(levelname)s %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
log = logging.getLogger(__name__)

# Build Flask app for DB access (uses same DATABASE_URL env var as backend)
from app import create_app  # noqa: E402 — import after logging setup

flask_app = create_app()


def send_report():
    with flask_app.app_context():
        try:
            from app.services.email_report_svc import generate_and_send_report
            generate_and_send_report()
        except Exception:
            log.exception("Daily report failed")


def send_purchase_forecast():
    with flask_app.app_context():
        try:
            from app.services.purchase_svc import send_weekly_email
            send_weekly_email()
        except Exception:
            log.exception("Weekly purchase forecast failed")


def run_loyalty_outbox():
    with flask_app.app_context():
        from app.extensions import db
        try:
            from app.services.loyalty_svc import process_outbox
            process_outbox()       # never raises; no-op while loyalty is off
        except Exception:
            log.exception("Loyalty outbox failed")
        finally:
            db.session.remove()


def run_loyalty_rewards_check():
    with flask_app.app_context():
        from app.extensions import db
        try:
            from app.services.loyalty_svc import refresh_rewards_cache
            refresh_rewards_cache()   # never raises; no-op while loyalty is off
        except Exception:
            log.exception("Loyalty rewards check failed")
        finally:
            db.session.remove()


def reports_enabled() -> bool:
    return os.environ.get('SCHEDULED_REPORTS', 'on').strip().lower() not in ('off', 'false', '0', 'no')


def build_scheduler(tz) -> BlockingScheduler:
    """Every job of this service, not started. Only the report jobs depend on
    SCHEDULED_REPORTS; the loyalty outbox is always scheduled."""
    scheduler = BlockingScheduler(timezone=tz)
    scheduler.add_job(run_loyalty_outbox, IntervalTrigger(seconds=60, timezone=tz),
                      id='loyalty_outbox', replace_existing=True,
                      max_instances=1, coalesce=True)
    # First run right after start, then hourly: the ribbon and the daily email
    # learn about new or renamed frequenteasy rewards without a refused PIN.
    scheduler.add_job(run_loyalty_rewards_check, IntervalTrigger(hours=1, timezone=tz),
                      id='loyalty_rewards', replace_existing=True,
                      next_run_time=datetime.now(timezone.utc),
                      max_instances=1, coalesce=True)
    if reports_enabled():
        purchase_hour = int(os.environ.get('PURCHASE_FORECAST_HOUR', '10'))
        scheduler.add_job(send_report, CronTrigger(hour=8, minute=0, timezone=tz),
                          id='daily_report', replace_existing=True)
        scheduler.add_job(send_purchase_forecast,
                          CronTrigger(day_of_week='sun', hour=purchase_hour, minute=0, timezone=tz),
                          id='weekly_purchase_forecast', replace_existing=True)
    return scheduler


if __name__ == '__main__':
    with flask_app.app_context():
        from app.services.venue_svc import bar_tz
        tz = bar_tz()

    scheduler = build_scheduler(tz)
    if reports_enabled():
        log.info("Scheduler ready (%s) — daily report 08:00; purchase forecast Sundays %02d:00;"
                 " loyalty outbox every 60 s; rewards check hourly", tz, int(os.environ.get('PURCHASE_FORECAST_HOUR', '10')))
    else:
        log.info("SCHEDULED_REPORTS=off — no reports will be sent from this install;"
                 " loyalty outbox every 60 s; rewards check hourly")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Scheduler stopped")
