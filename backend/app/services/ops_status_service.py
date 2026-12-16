"""Readiness and owner-facing operational snapshot. No secrets in the payload."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import AdminAuditLog, JobRun, TelegramOutbox, WebhookInbox
from app.db.revision import EXPECTED_ALEMBIC_REVISION
from app.services.heartbeat_service import heartbeat_is_fresh, latest_heartbeat_at
from app.services.retention_policy import retention_live_deletes_enabled


def metrics_token_ok(presented: str | None) -> bool:
    settings = get_settings()
    expected = settings.metrics_token
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented, expected)


def details_token_ok(presented: str | None) -> bool:
    settings = get_settings()
    expected = settings.health_details_token or settings.webhook_secret
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented, expected)


def sanitize_error(value: str | None, *, limit: int = 200) -> str | None:
    if not value:
        return None
    settings = get_settings()
    cleaned = " ".join(value.split())
    for secret in (
        settings.telegram_bot_token,
        settings.webhook_secret,
        settings.telegram_webhook_secret_token,
        settings.parser_api_token,
        settings.health_details_token,
        settings.llm_api_key,
        settings.jev_api_key,
    ):
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned[:limit]


async def _alembic_revision(session: AsyncSession) -> str | None:
    try:
        return (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()
    except Exception:
        return None


async def readiness(session: AsyncSession) -> tuple[bool, dict[str, object]]:
    settings = get_settings()
    db_ok = True
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    revision = await _alembic_revision(session) if db_ok else None
    schema_ok = revision == EXPECTED_ALEMBIC_REVISION
    reasons: list[str] = []
    if not db_ok:
        reasons.append("database")
    if not schema_ok:
        reasons.append("schema")
    worker_ok = True
    # Client prices leave through telegram_outbox. With CLIENT_PRICE_INLINE_DELIVERY
    # the web process drains that outbox and writes the worker heartbeat itself.
    # A separate backend-worker is required when inline delivery is off, or when
    # WEBHOOK_ASYNC_ENABLED is on. /ready still expects a fresh worker heartbeat
    # whenever autopublish or async webhooks are enabled.
    worker_required = (
        settings.webhook_async_enabled
        or settings.auto_publish_first_valid_price
        or settings.price_publish_via_outbox
        or settings.channel_price_offer_enabled
    )
    if worker_required:
        worker_at = await latest_heartbeat_at(session, "worker") if db_ok else None
        worker_ok = heartbeat_is_fresh(worker_at)
        if not worker_ok:
            reasons.append("worker")
    scheduler_ok = True
    if settings.scheduler_enabled or settings.scheduler_expected:
        scheduler_at = await latest_heartbeat_at(session, "scheduler") if db_ok else None
        scheduler_ok = heartbeat_is_fresh(scheduler_at)
        if not scheduler_ok:
            reasons.append("scheduler")
    ready = db_ok and schema_ok and worker_ok and scheduler_ok
    return ready, {
        "status": "ok" if ready else "not_ready",
        "db": "ok" if db_ok else "error",
        "schema": revision if schema_ok else "mismatch",
        "reasons": reasons,
    }


_SUPPORTED_LLM_PROVIDERS = frozenset({"openai", "openai_compatible", "openrouter", "ollama"})


def llm_configuration_snapshot() -> dict[str, object]:
    """C2: сконфигурирован ли LLM (без секретов в payload)."""
    settings = get_settings()
    provider = (settings.llm_provider or "").strip().lower()
    supported = provider in _SUPPORTED_LLM_PROVIDERS
    if provider == "ollama":
        configured = bool(settings.llm_model) and bool(settings.ollama_base_url)
    else:
        configured = (
            supported
            and bool(settings.llm_api_key)
            and bool(settings.llm_model)
            and bool(settings.llm_base_url)
        )
    return {
        "provider": provider or None,
        "supported_provider": supported,
        "configured": configured,
        "model": settings.llm_model,
    }


def _jev_details() -> dict[str, object]:
    from app.services.telemetry import jev_health_snapshot

    settings = get_settings()
    snapshot = jev_health_snapshot()
    return {
        "enabled": settings.jev_enabled,
        "shadow_mode": settings.jev_shadow_mode,
        "configured": bool((settings.jev_api_key or "").strip()) and bool(settings.jev_model),
        "model": settings.jev_model if settings.jev_enabled else None,
        **snapshot,
    }


async def _pending_outbox_count(session: AsyncSession, kind: str) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(TelegramOutbox)
                .where(
                    TelegramOutbox.kind == kind,
                    TelegramOutbox.status.in_(("pending", "processing")),
                )
            )
        ).scalar_one()
    )


async def _oldest_outbox_age(session: AsyncSession, kind: str, now: datetime) -> int | None:
    oldest = (
        await session.execute(
            select(func.min(TelegramOutbox.created_at)).where(
                TelegramOutbox.kind == kind,
                TelegramOutbox.status.in_(("pending", "processing")),
            )
        )
    ).scalar_one_or_none()
    if oldest is None:
        return None
    if oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=UTC)
    return int((now - oldest).total_seconds())


def retention_ops_snapshot() -> dict[str, object]:
    settings = get_settings()
    live = retention_live_deletes_enabled(settings)
    return {
        "dry_run": not live,
        "retention_dry_run": settings.retention_dry_run,
        "live_deletes": live,
        "scheduler_enabled": settings.scheduler_enabled,
        "inbox_days": settings.retention_inbox_days,
        "outbox_days": settings.retention_outbox_days,
        "parse_cache_days": settings.retention_parse_cache_days,
        "batch_size": settings.retention_batch_size,
    }


async def _latest_retention_audit(session: AsyncSession) -> dict[str, object] | None:
    row = (
        await session.execute(
            select(AdminAuditLog)
            .where(AdminAuditLog.action == "retention_run")
            .order_by(AdminAuditLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or not isinstance(row.new_state, dict):
        return None
    state = row.new_state
    return {
        "created_at": row.created_at.isoformat(),
        "dry_run": state.get("dry_run"),
        "live_deletes": state.get("live_deletes"),
        "inbox_candidates": state.get("inbox_candidates"),
        "outbox_candidates": state.get("outbox_candidates"),
        "cache_candidates": state.get("cache_candidates"),
        "cache_candidates_by_kind": state.get("cache_candidates_by_kind"),
        "deleted_inbox": state.get("deleted_inbox"),
        "deleted_outbox": state.get("deleted_outbox"),
        "deleted_cache": state.get("deleted_cache"),
    }


async def health_details(session: AsyncSession) -> dict[str, object]:
    ready, ready_body = await readiness(session)
    now = datetime.now(UTC)
    dead_inbox = int(
        (
            await session.execute(
                select(func.count())
                .select_from(WebhookInbox)
                .where(WebhookInbox.status == "dead", WebhookInbox.resolved_at.is_(None))
            )
        ).scalar_one()
    )
    uncertain = int(
        (
            await session.execute(
                select(func.count())
                .select_from(TelegramOutbox)
                .where(
                    TelegramOutbox.status == "uncertain",
                    TelegramOutbox.resolved_at.is_(None),
                )
            )
        ).scalar_one()
    )
    oldest_pending = (
        await session.execute(
            select(func.min(WebhookInbox.created_at)).where(WebhookInbox.status == "pending")
        )
    ).scalar_one_or_none()
    oldest_age = None
    if oldest_pending is not None:
        if oldest_pending.tzinfo is None:
            oldest_pending = oldest_pending.replace(tzinfo=UTC)
        oldest_age = int((now - oldest_pending).total_seconds())
    pending_client_prices = int(
        (
            await session.execute(
                select(func.count())
                .select_from(TelegramOutbox)
                .where(
                    TelegramOutbox.kind == "client_price",
                    TelegramOutbox.status.in_(("pending", "processing")),
                )
            )
        ).scalar_one()
    )
    oldest_client_price_at = (
        await session.execute(
            select(func.min(TelegramOutbox.created_at)).where(
                TelegramOutbox.kind == "client_price",
                TelegramOutbox.status.in_(("pending", "processing")),
            )
        )
    ).scalar_one_or_none()
    oldest_client_price_age = None
    if oldest_client_price_at is not None:
        if oldest_client_price_at.tzinfo is None:
            oldest_client_price_at = oldest_client_price_at.replace(tzinfo=UTC)
        oldest_client_price_age = int((now - oldest_client_price_at).total_seconds())
    runs = (
        await session.execute(select(JobRun).order_by(JobRun.finished_at.desc()).limit(10))
    ).scalars().all()
    morning_price_ready = False
    try:
        from app.services.parser_client import fetch_parser_ready

        morning_price_ready, _parser_body = await fetch_parser_ready()
    except Exception:
        morning_price_ready = False
    return {
        "ready": ready,
        "readiness": ready_body,
        "morning_price_ready": morning_price_ready,
        "dead_inbox": dead_inbox,
        "uncertain_outbox": uncertain,
        "oldest_pending_age_seconds": oldest_age,
        "pending_client_prices": pending_client_prices,
        "oldest_client_price_age_seconds": oldest_client_price_age,
        "pending_price_publishes": await _pending_outbox_count(session, "price_publish"),
        "oldest_price_publish_age_seconds": await _oldest_outbox_age(session, "price_publish", now),
        "auto_publish_first_valid_price": get_settings().auto_publish_first_valid_price,
        "price_publish_via_outbox": get_settings().price_publish_via_outbox,
        "recent_jobs": [
            {
                "job_name": row.job_name,
                "status": row.status,
                "finished_at": row.finished_at.isoformat(),
                "error_type": row.error_type,
            }
            for row in runs
        ],
        "commit_sha": get_settings().commit_sha,
        "llm": llm_configuration_snapshot(),
        "jev": _jev_details(),
        "retention": retention_ops_snapshot(),
        "last_retention_run": await _latest_retention_audit(session),
    }
