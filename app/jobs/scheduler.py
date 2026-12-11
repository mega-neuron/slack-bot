import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import get_settings
from app.jobs.deals import run_airtable_sync
from app.jobs.tasks import run_poll, run_weekly_report

log = logging.getLogger(__name__)


def _safe(job):
    def wrapper():
        try:
            job()
        except Exception:
            log.exception("Scheduled job %s failed", job.__name__)

    wrapper.__name__ = job.__name__
    return wrapper


def _add_jobs(scheduler: BaseScheduler) -> BaseScheduler:
    settings = get_settings()
    scheduler.add_job(
        _safe(run_poll), "interval", minutes=settings.poll_interval_minutes, max_instances=1, coalesce=True
    )
    scheduler.add_job(
        _safe(run_weekly_report),
        CronTrigger(day_of_week=settings.report_day_of_week, hour=settings.report_hour, timezone=settings.timezone),
        max_instances=1,
    )
    if settings.airtable_enabled:
        scheduler.add_job(
            _safe(run_airtable_sync),
            "interval",
            minutes=settings.airtable_sync_interval_minutes,
            max_instances=1,
            coalesce=True,
        )
    log.info(
        "Scheduler started: poll every %d min, report %s %02d:00 %s",
        settings.poll_interval_minutes,
        settings.report_day_of_week,
        settings.report_hour,
        settings.timezone,
    )
    return scheduler


def run_scheduler() -> None:
    """Run the scheduler in the foreground."""
    _add_jobs(BlockingScheduler(timezone=get_settings().timezone)).start()


def start_background_scheduler() -> BackgroundScheduler:
    """Run the scheduler in a background thread (used when the Slack bot runs in the same process)."""
    scheduler = _add_jobs(BackgroundScheduler(timezone=get_settings().timezone))
    scheduler.start()
    return scheduler
