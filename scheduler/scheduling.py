"""AsyncIOScheduler lifecycle and cron registration."""

from __future__ import annotations

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import Settings
from scheduler.expiry_alerts import ExpiryAlertJob

EXPIRY_JOB_ID = "expiry-alerts"


def build_scheduler(job: ExpiryAlertJob, settings: Settings) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=settings.tzinfo)
    trigger = CronTrigger(
        hour=settings.expiry_alert_hour,
        minute=settings.expiry_alert_minute,
        timezone=settings.tzinfo,
    )
    scheduler.add_job(
        job.run,
        trigger=trigger,
        id=EXPIRY_JOB_ID,
        name="Daily expiry alerts",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3_600,
    )
    return scheduler
