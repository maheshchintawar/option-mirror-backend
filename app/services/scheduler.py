"""
Runs the daily 3pm reminder and periodic (weekly/monthly) performance
summaries via WhatsApp, using APScheduler's BackgroundScheduler running
inside the same FastAPI process.

Working-day definition: Mon-Fri, per spec ("every working day"). This
does NOT account for NSE market holidays (Diwali, Republic Day, etc.) --
worth revisiting if false-positive reminders on holidays turn out to be
annoying in practice; simple enough to add an NSE holiday-calendar check
later without restructuring this.
"""

from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.db.base import SessionLocal
from app.db.models.trade import TradeCopy
from app.services.whatsapp import send_alert

IST = timezone(timedelta(hours=5, minutes=30))

_scheduler: BackgroundScheduler | None = None


def send_daily_reminder():
    send_alert(
        alert_type="daily_reminder",
        alert_key=f"daily_reminder:{datetime.now(IST).date()}",
        params=[datetime.now(IST).strftime("%d %b %Y")],
    )


def _summary_for_period(days: int) -> dict:
    db = SessionLocal()
    try:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        trades = db.query(TradeCopy).filter(TradeCopy.created_at >= since).all()
        return {
            "total": len(trades),
            "copied": sum(1 for t in trades if t.status == "copied"),
            "paper": sum(1 for t in trades if t.status == "paper"),
            "failed": sum(1 for t in trades if t.status == "failed"),
            "skipped": sum(1 for t in trades if t.status == "skipped"),
            "corrections": sum(1 for t in trades if t.is_correction),
        }
    finally:
        db.close()


def send_weekly_summary():
    s = _summary_for_period(7)
    send_alert(
        alert_type="weekly_summary",
        alert_key=f"weekly_summary:{datetime.now(IST).date()}",
        params=[str(s["total"]), str(s["copied"] + s["paper"]), str(s["failed"] + s["skipped"]), str(s["corrections"])],
    )


def send_monthly_summary():
    s = _summary_for_period(30)
    send_alert(
        alert_type="monthly_summary",
        alert_key=f"monthly_summary:{datetime.now(IST).date()}",
        params=[str(s["total"]), str(s["copied"] + s["paper"]), str(s["failed"] + s["skipped"]), str(s["corrections"])],
    )


def reset_daily_loss_limit():
    """
    Resets daily_loss_limit back to the user-configured default every
    weekday morning before market open -- so a limit changed for
    testing, or cleared entirely, doesn't silently persist indefinitely.
    """
    from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings

    db = SessionLocal()
    try:
        app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
        if app_settings is not None:
            app_settings.daily_loss_limit = app_settings.default_daily_loss_limit
            db.commit()
    finally:
        db.close()


def start_scheduler():
    global _scheduler
    if _scheduler is not None:
        return

    _scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
    _scheduler.add_job(reset_daily_loss_limit, CronTrigger(day_of_week="mon-fri", hour=9, minute=10), id="reset_daily_loss_limit")
    _scheduler.add_job(send_daily_reminder, CronTrigger(day_of_week="mon-fri", hour=15, minute=0), id="daily_reminder")
    _scheduler.add_job(send_weekly_summary, CronTrigger(day_of_week="sat", hour=9, minute=0), id="weekly_summary")
    _scheduler.add_job(send_monthly_summary, CronTrigger(day="1", hour=9, minute=0), id="monthly_summary")
    _scheduler.start()


def shutdown_scheduler():
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
