"""Cron job endpoints for manual /jobs/* execution."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db, get_engine
from app.jobs import (
    run_daily_report,
    run_llm_billing_reminder,
    run_morning_price,
    run_price_sync_job,
    run_recheck_due,
    run_supplier_bot_sync,
)
from app.telegram.client import TelegramClientProtocol, get_telegram_client
from app.telegram.deps import verify_webhook_secret
from app.utils.job_lock import job_connection_lock

router = APIRouter(prefix="/jobs", tags=["jobs"])

JobResult = dict[str, Any]
JobRunner = Callable[[AsyncSession, TelegramClientProtocol], Awaitable[JobResult]]


class DailyReportPayload(BaseModel):
    period: Literal["day", "week"]


async def _run_locked(
    session: AsyncSession,
    lock_name: str,
    runner: JobRunner,
) -> JobResult:
    """Run a job under a distributed advisory lock; skip if already running."""
    from app.services.audit_service import record_admin_mutation
    from app.services.job_run_service import record_job_run

    async with job_connection_lock(get_engine(), lock_name) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "already_running"}
        started = datetime.now(UTC)
        try:
            result = await runner(session, get_telegram_client())
            await record_job_run(lock_name, "ok", started)
            await record_admin_mutation(
                session,
                action="manual_job_run",
                entity_type="job",
                entity_id=lock_name,
                new_state={"status": "ok"},
            )
            return result
        except Exception as exc:
            await record_job_run(lock_name, "failed", started, error_type=type(exc).__name__)
            await record_admin_mutation(
                session,
                action="manual_job_run",
                entity_type="job",
                entity_id=lock_name,
                new_state={"status": "failed", "error_type": type(exc).__name__},
                outcome="failed",
            )
            raise


@router.post("/daily-report", dependencies=[Depends(verify_webhook_secret)])
async def daily_report_job(
    payload: DailyReportPayload,
    session: AsyncSession = Depends(get_db),
) -> JobResult:
    async def _runner(
        job_session: AsyncSession,
        telegram: TelegramClientProtocol,
    ) -> JobResult:
        return dict(
            await run_daily_report(
                job_session,
                telegram,
                period=payload.period,
            )
        )

    return await _run_locked(
        session,
        f"daily-report-{payload.period}",
        _runner,
    )


@router.post("/morning-price", dependencies=[Depends(verify_webhook_secret)])
async def morning_price_job(
    session: AsyncSession = Depends(get_db),
) -> JobResult:
    """Cron entry for §9.5 morning price pipeline. Always 200 when handled."""
    return await _run_locked(
        session,
        "morning-price",
        run_morning_price,
    )


@router.post("/supplier-bot-sync", dependencies=[Depends(verify_webhook_secret)])
async def supplier_bot_sync_job(
    session: AsyncSession = Depends(get_db),
) -> JobResult:
    return await _run_locked(session, "supplier_bot_sync", run_supplier_bot_sync)


@router.post("/price-sync", dependencies=[Depends(verify_webhook_secret)])
async def price_sync_job(
    session: AsyncSession = Depends(get_db),
) -> JobResult:
    """Cron entry for periodic price channel sync (§9.5.1). Always 200 when handled."""
    return await _run_locked(session, "price-sync", run_price_sync_job)


@router.post("/recheck-due", dependencies=[Depends(verify_webhook_secret)])
async def recheck_due_job(
    session: AsyncSession = Depends(get_db),
) -> JobResult:
    """Cron entry for §9.4 recheck poller. Always 200 when handled."""
    return await _run_locked(
        session,
        "recheck-due",
        run_recheck_due,
    )


@router.post("/llm-billing-reminder", dependencies=[Depends(verify_webhook_secret)])
async def llm_billing_reminder_job(
    session: AsyncSession = Depends(get_db),
) -> JobResult:
    """Cron entry for monthly LLM top-up reminder. Always 200 when handled."""
    return await _run_locked(
        session,
        "llm-billing-reminder",
        run_llm_billing_reminder,
    )
