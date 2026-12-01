"""In-process APScheduler setup for periodic backend jobs."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.session import get_engine, get_scheduler_session_factory
from app.jobs import (
    run_daily_report,
    run_llm_billing_reminder,
    run_morning_price,
    run_price_sync_job,
    run_recheck_due,
    run_supplier_bot_sync,
)
from app.services.alert_service import send_admin_alert
from app.telegram.client import TelegramClientProtocol, get_telegram_client
from app.utils.job_lock import job_connection_lock


class JobSpec(NamedTuple):
    job_id: str
    cron: str
    name: str
    timeout_seconds: float
    alert_on_failure: bool
    misfire_grace_time: int


# Timeouts are safety nets vs hung I/O; morning-price allows parser+LLM headroom.
# misfire_grace_time is per-job: monthly reminder can tolerate a longer outage.
# morning-price at 11:00 MSK: suppliers post in price channels 08:00–11:00;
# realtime listener already writes parser_posts; this job pulls them into zakupki.
def _price_sync_cron(settings: Settings) -> str | None:
    """Cron «каждые N минут в окне PRICE_SYNC_CRON_HOURS» или None при 0."""
    interval = settings.price_sync_interval_minutes
    if interval <= 0:
        return None
    minutes = "0" if interval >= 60 else f"*/{interval}"
    return f"{minutes} {settings.price_sync_cron_hours} * * *"


def build_job_specs(settings: Settings) -> tuple[JobSpec, ...]:
    specs: list[JobSpec] = [
        JobSpec("morning_price", "0 11 * * *", "morning-price", 300.0, True, 300),
        JobSpec("supplier_bot_sync", "10 11 * * *", "supplier_bot_sync", 300.0, True, 300),
    ]
    price_sync_cron = _price_sync_cron(settings)
    if price_sync_cron is not None:
        specs.append(
            JobSpec("price_sync", price_sync_cron, "price-sync", 300.0, True, 300)
        )
    if settings.supplier_rfq_enabled:
        specs.append(JobSpec("recheck_due", "*/15 * * * *", "recheck-due", 120.0, False, 300))
    specs.extend(
        (
            JobSpec("daily_report_day", "0 21 * * *", "daily-report-day", 60.0, False, 300),
            JobSpec("weekly_report", "0 9 * * 1", "weekly-report", 60.0, False, 300),
            JobSpec(
                "llm_billing_reminder",
                f"0 9 {settings.llm_billing_reminder_day} * *",
                "llm-billing-reminder",
                60.0,
                True,
                3600,
            ),
            JobSpec("retention", "30 3 * * *", "retention", 120.0, False, 3600),
        )
    )
    return tuple(specs)


async def _run_guarded(
    job_name: str,
    runner: Callable[[AsyncSession, TelegramClientProtocol], Awaitable[Any]],
    *,
    timeout_seconds: float,
    alert_on_failure: bool,
) -> None:
    logger.info("Job {} started", job_name)
    started = datetime.now(UTC)
    session_factory = get_scheduler_session_factory()
    telegram = get_telegram_client()
    async with session_factory() as session:
        async with job_connection_lock(get_engine(), job_name) as acquired:
            if not acquired:
                logger.info(
                    "Job {} skipped: already running on another instance", job_name
                )
                return

            from app.services.telemetry import observe_cron

            try:
                with observe_cron(job_name):
                    await asyncio.wait_for(
                        runner(session, telegram),
                        timeout=timeout_seconds,
                    )
                logger.info("Job {} finished successfully", job_name)
                await _record_job_run(job_name, "ok", started)
            except Exception as exc:
                try:
                    await session.rollback()
                except Exception:
                    logger.exception("Job {} rollback failed after error", job_name)
                err_type = type(exc).__name__
                logger.exception("Job {} failed: {}", job_name, err_type)
                await _record_job_run(job_name, "failed", started, error_type=err_type)
                if alert_on_failure:
                    await send_admin_alert(
                        (
                            f"⚠️ Job {job_name} failed\n"
                            f"Error: {err_type}\n"
                            "Check backend logs and parser availability."
                        ),
                        telegram=telegram,
                    )


async def job_morning_price() -> None:
    await _run_guarded(
        "morning-price",
        run_morning_price,
        timeout_seconds=300.0,
        alert_on_failure=True,
    )


async def job_supplier_bot_sync() -> None:
    await _run_guarded(
        "supplier_bot_sync",
        run_supplier_bot_sync,
        timeout_seconds=300.0,
        alert_on_failure=True,
    )


async def job_price_sync() -> None:
    await _run_guarded(
        "price-sync",
        run_price_sync_job,
        timeout_seconds=300.0,
        alert_on_failure=True,
    )


async def job_recheck_due() -> None:
    await _run_guarded(
        "recheck-due",
        run_recheck_due,
        timeout_seconds=120.0,
        alert_on_failure=False,
    )


async def job_daily_report_day() -> None:
    await _run_guarded(
        "daily-report-day",
        lambda session, telegram: run_daily_report(
            session,
            telegram,
            period="day",
        ),
        timeout_seconds=60.0,
        alert_on_failure=False,
    )


async def job_weekly_report() -> None:
    await _run_guarded(
        "weekly-report",
        lambda session, telegram: run_daily_report(
            session,
            telegram,
            period="week",
        ),
        timeout_seconds=60.0,
        alert_on_failure=False,
    )


async def _record_job_run(
    job_name: str,
    status: str,
    started: datetime,
    *,
    error_type: str | None = None,
) -> None:
    from app.services.job_run_service import record_job_run

    await record_job_run(job_name, status, started, error_type=error_type)


async def job_retention() -> None:
    from app.services.retention_service import run_retention

    await _run_guarded(
        "retention",
        lambda session, telegram: run_retention(session),
        timeout_seconds=120.0,
        alert_on_failure=False,
    )


async def job_llm_billing_reminder() -> None:
    await _run_guarded(
        "llm-billing-reminder",
        run_llm_billing_reminder,
        timeout_seconds=60.0,
        alert_on_failure=True,
    )


_JOB_CALLABLES: dict[str, Callable[[], Awaitable[None]]] = {
    "morning_price": job_morning_price,
    "supplier_bot_sync": job_supplier_bot_sync,
    "price_sync": job_price_sync,
    "recheck_due": job_recheck_due,
    "daily_report_day": job_daily_report_day,
    "weekly_report": job_weekly_report,
    "llm_billing_reminder": job_llm_billing_reminder,
    "retention": job_retention,
}


def setup_scheduler() -> AsyncIOScheduler:
    settings = get_settings()
    tz = ZoneInfo(settings.tz)
    scheduler = AsyncIOScheduler(timezone=tz)
    defaults = {"max_instances": 1, "coalesce": True}

    for spec in build_job_specs(settings):
        scheduler.add_job(
            _JOB_CALLABLES[spec.job_id],
            CronTrigger.from_crontab(spec.cron, timezone=tz),
            id=spec.job_id,
            misfire_grace_time=spec.misfire_grace_time,
            **defaults,
        )
    return scheduler


def main() -> None:
    """Scheduler process. Web should set SCHEDULER_ENABLED=false when this runs."""
    asyncio.run(_scheduler_main())


async def _scheduler_main() -> None:
    stop = asyncio.Event()
    try:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGINT, stop.set)
        loop.add_signal_handler(signal.SIGTERM, stop.set)
    except (NotImplementedError, ValueError):
        pass
    scheduler = setup_scheduler()
    scheduler.start()
    instance_id = os.environ.get("HOSTNAME", "backend-scheduler")
    logger.info("Scheduler process started")
    while not stop.is_set():
        try:
            factory = get_scheduler_session_factory()
            async with factory() as session:
                from app.services.heartbeat_service import touch_heartbeat

                await touch_heartbeat(
                    session, process_type="scheduler", instance_id=instance_id
                )
                await session.commit()
        except Exception as exc:
            logger.warning("Scheduler heartbeat failed: {}", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=15)
        except TimeoutError:
            continue
    scheduler.shutdown(wait=True)
    from app.db.session import dispose_engine

    await dispose_engine()


if __name__ == "__main__":
    main()
