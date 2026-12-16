"""Delete terminal queue rows, expired cache, old price drafts, and job runs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    JobRun,
    ParseCache,
    ParsedItem,
    PriceListDraft,
    RawPrice,
    TelegramOutbox,
    WebhookInbox,
)
from app.services.audit_service import record_audit
from app.services.price_service import _APPROVED_DRAFT_STATUSES_LOOKUP
from app.services.retention_policy import retention_live_deletes_enabled
from app.telegram.client import TelegramClientProtocol


async def _cache_candidates_by_kind(session: AsyncSession, cutoff: datetime) -> dict[str, int]:
    rows = (
        await session.execute(
            select(ParseCache.kind, func.count())
            .where(ParseCache.created_at < cutoff)
            .group_by(ParseCache.kind)
        )
    ).all()
    return {str(kind): int(count) for kind, count in rows}


async def _count_inbox(session: AsyncSession, cutoff: datetime) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(WebhookInbox)
                .where(
                    WebhookInbox.status == "done",
                    WebhookInbox.processed_at.is_not(None),
                    WebhookInbox.processed_at < cutoff,
                )
            )
        ).scalar_one()
    )


async def _count_outbox(session: AsyncSession, cutoff: datetime) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(TelegramOutbox)
                .where(
                    TelegramOutbox.status == "sent",
                    TelegramOutbox.sent_at.is_not(None),
                    TelegramOutbox.sent_at < cutoff,
                )
            )
        ).scalar_one()
    )


async def _delete_price_draft_batch(
    session: AsyncSession,
    *,
    cutoff: datetime,
    keep_approved_id: int | None,
    batch: int,
) -> int:
    age = func.coalesce(PriceListDraft.approved_at, PriceListDraft.generated_at)
    stale_terminal = PriceListDraft.status.in_(("superseded", "rejected")) & (age < cutoff)
    stale_approved = PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES_LOOKUP) & (age < cutoff)
    if keep_approved_id is not None:
        stale_approved = stale_approved & (PriceListDraft.id != keep_approved_id)
    ids = (
        await session.execute(
            select(PriceListDraft.id)
            .where(or_(stale_terminal, stale_approved))
            .limit(batch)
        )
    ).scalars().all()
    if not ids:
        return 0
    result = await session.execute(delete(PriceListDraft).where(PriceListDraft.id.in_(ids)))
    return int(result.rowcount or 0)


async def run_retention(
    session: AsyncSession,
    *,
    telegram: TelegramClientProtocol | None = None,
) -> dict[str, int | bool]:
    settings = get_settings()
    now = datetime.now(UTC)
    inbox_cutoff = now - timedelta(days=settings.retention_inbox_days)
    outbox_cutoff = now - timedelta(days=settings.retention_outbox_days)
    cache_cutoff = now - timedelta(days=settings.retention_parse_cache_days)
    draft_cutoff = now - timedelta(days=settings.price_draft_retention_days)
    job_runs_cutoff = now - timedelta(days=settings.retention_job_runs_days)
    failures: list[str] = []

    inbox_count = await _count_inbox(session, inbox_cutoff)
    outbox_count = await _count_outbox(session, outbox_cutoff)
    cache_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(ParseCache)
                .where(ParseCache.created_at < cache_cutoff)
            )
        ).scalar_one()
    )
    cache_by_kind = await _cache_candidates_by_kind(session, cache_cutoff)
    job_runs_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(JobRun)
                .where(JobRun.started_at < job_runs_cutoff)
            )
        ).scalar_one()
    )
    live_deletes = retention_live_deletes_enabled(settings)
    keep_approved_id = await session.scalar(
        select(PriceListDraft.id)
        .where(PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES_LOOKUP))
        .order_by(PriceListDraft.approved_at.desc().nulls_last(), PriceListDraft.id.desc())
        .limit(1)
    )

    deleted_inbox = 0
    deleted_outbox = 0
    deleted_cache = 0
    deleted_drafts = 0
    deleted_parsed = 0
    deleted_raw = 0
    deleted_job_runs = 0
    if live_deletes:
        batch = settings.retention_batch_size
        try:
            inbox_ids = (
                await session.execute(
                    select(WebhookInbox.id)
                    .where(
                        WebhookInbox.status == "done",
                        WebhookInbox.processed_at.is_not(None),
                        WebhookInbox.processed_at < inbox_cutoff,
                    )
                    .limit(batch)
                )
            ).scalars().all()
            if inbox_ids:
                result = await session.execute(
                    delete(WebhookInbox).where(WebhookInbox.id.in_(inbox_ids))
                )
                deleted_inbox = int(result.rowcount or 0)

            outbox_ids = (
                await session.execute(
                    select(TelegramOutbox.id)
                    .where(
                        TelegramOutbox.status == "sent",
                        TelegramOutbox.sent_at.is_not(None),
                        TelegramOutbox.sent_at < outbox_cutoff,
                    )
                    .limit(batch)
                )
            ).scalars().all()
            if outbox_ids:
                result = await session.execute(
                    delete(TelegramOutbox).where(TelegramOutbox.id.in_(outbox_ids))
                )
                deleted_outbox = int(result.rowcount or 0)

            cache_ids = (
                await session.execute(
                    select(ParseCache.id).where(ParseCache.created_at < cache_cutoff).limit(batch)
                )
            ).scalars().all()
            if cache_ids:
                result = await session.execute(
                    delete(ParseCache).where(ParseCache.id.in_(cache_ids))
                )
                deleted_cache = int(result.rowcount or 0)

            deleted_drafts = await _delete_price_draft_batch(
                session,
                cutoff=draft_cutoff,
                keep_approved_id=int(keep_approved_id) if keep_approved_id else None,
                batch=batch,
            )
            if deleted_drafts:
                from app.services.approved_price_list_cache import (
                    invalidate_approved_price_list_cache,
                )

                invalidate_approved_price_list_cache()

            parsed_ids = (
                await session.execute(
                    select(ParsedItem.id)
                    .where(ParsedItem.created_at < draft_cutoff)
                    .limit(batch)
                )
            ).scalars().all()
            if parsed_ids:
                result = await session.execute(
                    delete(ParsedItem).where(ParsedItem.id.in_(parsed_ids))
                )
                deleted_parsed = int(result.rowcount or 0)

            raw_ids = (
                await session.execute(
                    select(RawPrice.id)
                    .where(RawPrice.received_at < draft_cutoff)
                    .limit(batch)
                )
            ).scalars().all()
            if raw_ids:
                result = await session.execute(delete(RawPrice).where(RawPrice.id.in_(raw_ids)))
                deleted_raw = int(result.rowcount or 0)

            job_run_ids = (
                await session.execute(
                    select(JobRun.id).where(JobRun.started_at < job_runs_cutoff).limit(batch)
                )
            ).scalars().all()
            if job_run_ids:
                result = await session.execute(delete(JobRun).where(JobRun.id.in_(job_run_ids)))
                deleted_job_runs = int(result.rowcount or 0)
        except Exception as exc:
            logger.exception("retention delete batch failed")
            failures.append(str(exc))
            await session.rollback()
            deleted_inbox = 0
            deleted_outbox = 0
            deleted_cache = 0
            deleted_drafts = 0
            deleted_parsed = 0
            deleted_raw = 0
            deleted_job_runs = 0

    if failures and live_deletes and telegram is not None:
        from app.services.alert_service import notify_operators

        await notify_operators(
            session,
            f"retention_failed: {'; '.join(failures)[:500]}",
            telegram=telegram,
        )

    await record_audit(
        session,
        action="retention_run",
        entity_type="retention",
        entity_id="queue_parse_cache_drafts",
        new_state={
            "dry_run": not live_deletes,
            "retention_dry_run": settings.retention_dry_run,
            "live_deletes": live_deletes,
            "scheduler_enabled": settings.scheduler_enabled,
            "inbox_candidates": inbox_count,
            "outbox_candidates": outbox_count,
            "cache_candidates": cache_count,
            "cache_candidates_by_kind": cache_by_kind,
            "job_runs_candidates": job_runs_count,
            "deleted_inbox": deleted_inbox,
            "deleted_outbox": deleted_outbox,
            "deleted_cache": deleted_cache,
            "deleted_drafts": deleted_drafts,
            "deleted_parsed": deleted_parsed,
            "deleted_raw": deleted_raw,
            "deleted_job_runs": deleted_job_runs,
            "keep_approved_draft_id": keep_approved_id,
            "failures": failures,
        },
    )
    await session.commit()
    return {
        "dry_run": not live_deletes,
        "retention_dry_run": settings.retention_dry_run,
        "live_deletes": live_deletes,
        "inbox_candidates": inbox_count,
        "outbox_candidates": outbox_count,
        "cache_candidates": cache_count,
        "cache_candidates_by_kind": cache_by_kind,
        "job_runs_candidates": job_runs_count,
        "deleted_inbox": deleted_inbox,
        "deleted_outbox": deleted_outbox,
        "deleted_cache": deleted_cache,
        "deleted_drafts": deleted_drafts,
        "deleted_parsed": deleted_parsed,
        "deleted_raw": deleted_raw,
        "deleted_job_runs": deleted_job_runs,
    }