"""Liveness, readiness, metrics, and dead-letter replay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.db.models import AdminAuditLog, ParseCache, TelegramOutbox, WebhookInbox
from app.services.dlq_service import ReplayNeedsConfirmation, replay_outbox
from app.services.heartbeat_service import touch_heartbeat
from app.services.ops_status_service import sanitize_error
from app.services.retention_service import run_retention


@pytest.mark.asyncio
async def test_live_ready_and_metrics(client) -> None:
    live = await client.get("/live")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"

    ready = await client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["schema"] != "mismatch"

    hidden = await client.get("/health/details")
    assert hidden.status_code == 401
    details = await client.get(
        "/health/details",
        headers={"X-Internal-Token": "test-webhook-secret"},
    )
    assert details.status_code == 200
    body = details.json()
    assert "dead_inbox" in body
    assert "retention" in body
    assert body["retention"]["live_deletes"] is False
    assert body["retention"]["dry_run"] is True
    assert body["retention"]["retention_dry_run"] is True

    metrics = await client.get("/metrics")
    assert metrics.status_code == 401
    metrics = await client.get(
        "/metrics",
        headers={"X-Metrics-Token": "test-metrics-token"},
    )
    assert metrics.status_code == 200
    assert "zakupki_inbox_pending" in metrics.text


@pytest.mark.asyncio
async def test_ready_requires_worker_when_async(client) -> None:
    settings = get_settings()
    previous = settings.webhook_async_enabled
    settings.webhook_async_enabled = True
    try:
        response = await client.get("/ready")
    finally:
        settings.webhook_async_enabled = previous
    assert response.status_code == 503
    assert "worker" in response.json()["reasons"]


@pytest.mark.asyncio
async def test_ready_requires_worker_when_auto_publish(client) -> None:
    """AUTO_PUBLISH delivers client prices only via the outbox worker."""
    settings = get_settings()
    previous = settings.auto_publish_first_valid_price
    settings.auto_publish_first_valid_price = True
    try:
        response = await client.get("/ready")
    finally:
        settings.auto_publish_first_valid_price = previous
    assert response.status_code == 503
    assert "worker" in response.json()["reasons"]


@pytest.mark.asyncio
async def test_health_details_exposes_pending_client_prices(client) -> None:
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        session.add(
            TelegramOutbox(
                dedupe_key="health-client-price-1",
                chat_id=-1001,
                kind="client_price",
                text="Цена: 91 500",
                status="pending",
            )
        )
        await session.commit()
    try:
        details = await client.get(
            "/health/details",
            headers={"X-Internal-Token": "test-webhook-secret"},
        )
    finally:
        async with factory() as session:
            row = await session.scalar(
                select(TelegramOutbox).where(
                    TelegramOutbox.dedupe_key == "health-client-price-1"
                )
            )
            if row is not None:
                await session.delete(row)
                await session.commit()
    assert details.status_code == 200
    body = details.json()
    assert body["pending_client_prices"] >= 1
    assert body["oldest_client_price_age_seconds"] is not None
    assert body["auto_publish_first_valid_price"] is False


@pytest.mark.asyncio
async def test_ready_requires_scheduler_when_expected(client, db_session) -> None:
    settings = get_settings()
    previous_enabled = settings.scheduler_enabled
    previous_expected = settings.scheduler_expected
    settings.scheduler_enabled = False
    settings.scheduler_expected = True
    try:
        response = await client.get("/ready")
    finally:
        settings.scheduler_enabled = previous_enabled
        settings.scheduler_expected = previous_expected
    assert response.status_code == 503
    assert "scheduler" in response.json()["reasons"]


@pytest.mark.asyncio
async def test_ready_ok_with_fresh_scheduler_heartbeat(client) -> None:
    from app.db.session import get_session_factory

    settings = get_settings()
    previous_enabled = settings.scheduler_enabled
    previous_expected = settings.scheduler_expected
    settings.scheduler_enabled = False
    settings.scheduler_expected = True
    try:
        factory = get_session_factory()
        async with factory() as session:
            await touch_heartbeat(
                session,
                process_type="scheduler",
                instance_id="test-scheduler-ready",
            )
            await session.commit()
        response = await client.get("/ready")
    finally:
        settings.scheduler_enabled = previous_enabled
        settings.scheduler_expected = previous_expected
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_sanitize_error_strips_token() -> None:
    token = get_settings().telegram_bot_token
    assert token not in (sanitize_error(f"boom {token}") or "")
    assert "[redacted]" in (sanitize_error(f"boom {token}") or "")


@pytest.mark.asyncio
async def test_uncertain_ask_needs_confirmation(db_session) -> None:
    row = TelegramOutbox(
        dedupe_key="ops-ask",
        chat_id=1,
        kind="ask",
        text="price?",
        status="uncertain",
        attempts=2,
    )
    db_session.add(row)
    await db_session.flush()
    with pytest.raises(ReplayNeedsConfirmation):
        await replay_outbox(db_session, row.id, actor_telegram_id=7, confirmed=False)
    assert await replay_outbox(db_session, row.id, actor_telegram_id=7, confirmed=True) == "replayed"
    await db_session.refresh(row)
    assert row.status == "pending"
    assert row.attempts == 0
    audit = (await db_session.execute(select(AdminAuditLog))).scalars().all()
    assert any(item.action == "dlq_replay" for item in audit)


@pytest.mark.asyncio
async def test_retention_dry_run_keeps_rows_and_live_delete_keeps_pending(db_session) -> None:
    old = datetime.now(UTC) - timedelta(days=90)
    done = WebhookInbox(
        tg_update_id=91001,
        payload={},
        status="done",
        processed_at=old,
        created_at=old,
    )
    pending = WebhookInbox(
        tg_update_id=91002,
        payload={},
        status="pending",
        created_at=old,
    )
    db_session.add_all([done, pending])
    await db_session.flush()

    settings = get_settings()
    previous_dry = settings.retention_dry_run
    previous_sched = settings.scheduler_enabled
    settings.retention_dry_run = True
    settings.scheduler_enabled = False
    try:
        report = await run_retention(db_session)
    finally:
        settings.retention_dry_run = previous_dry
        settings.scheduler_enabled = previous_sched
    assert report["dry_run"] is True
    assert report["live_deletes"] is False
    assert int(report["inbox_candidates"]) >= 1
    still_there = (
        await db_session.execute(select(WebhookInbox.id).where(WebhookInbox.tg_update_id == 91001))
    ).scalar_one_or_none()
    assert still_there is not None

    settings.retention_dry_run = False
    settings.scheduler_enabled = True
    try:
        await run_retention(db_session)
    finally:
        settings.retention_dry_run = previous_dry
        settings.scheduler_enabled = previous_sched
    done_left = (
        await db_session.execute(select(WebhookInbox.id).where(WebhookInbox.tg_update_id == 91001))
    ).scalar_one_or_none()
    pending_left = (
        await db_session.execute(select(WebhookInbox.id).where(WebhookInbox.tg_update_id == 91002))
    ).scalar_one_or_none()
    assert done_left is None
    assert pending_left is not None


@pytest.mark.asyncio
async def test_retention_live_delete_blocked_without_scheduler(db_session) -> None:
    old = datetime.now(UTC) - timedelta(days=90)
    done = WebhookInbox(
        tg_update_id=91003,
        payload={},
        status="done",
        processed_at=old,
        created_at=old,
    )
    db_session.add(done)
    await db_session.flush()

    settings = get_settings()
    previous_dry = settings.retention_dry_run
    previous_sched = settings.scheduler_enabled
    settings.retention_dry_run = False
    settings.scheduler_enabled = False
    try:
        report = await run_retention(db_session)
    finally:
        settings.retention_dry_run = previous_dry
        settings.scheduler_enabled = previous_sched
    assert report["live_deletes"] is False
    still_there = (
        await db_session.execute(select(WebhookInbox.id).where(WebhookInbox.tg_update_id == 91003))
    ).scalar_one_or_none()
    assert still_there is not None


@pytest.mark.asyncio
async def test_retention_audit_lists_stale_cache_by_kind(db_session) -> None:
    stale = datetime.now(UTC) - timedelta(days=30)
    db_session.add(
        ParseCache(
            content_hash="deadbeef-supplier-reply-kind-audit",
            kind="supplier_reply",
            result_json={"ok": True},
            created_at=stale,
        )
    )
    await db_session.flush()

    settings = get_settings()
    previous_dry = settings.retention_dry_run
    settings.retention_dry_run = True
    try:
        report = await run_retention(db_session)
    finally:
        settings.retention_dry_run = previous_dry
    assert report["cache_candidates_by_kind"].get("supplier_reply", 0) >= 1
    row = (
        await db_session.execute(
            select(AdminAuditLog).where(AdminAuditLog.action == "retention_run").order_by(AdminAuditLog.id.desc())
        )
    ).scalars().first()
    assert row is not None
    assert row.new_state["cache_candidates_by_kind"].get("supplier_reply", 0) >= 1


@pytest.mark.asyncio
async def test_retention_persists_dry_run_and_live_delete(engine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    marker = 91004
    settings = get_settings()
    previous = {
        "retention_dry_run": settings.retention_dry_run,
        "scheduler_enabled": settings.scheduler_enabled,
        "retention_outbox_days": settings.retention_outbox_days,
        "retention_parse_cache_days": settings.retention_parse_cache_days,
        "price_draft_retention_days": settings.price_draft_retention_days,
        "retention_job_runs_days": settings.retention_job_runs_days,
    }
    async with factory() as session:
        baseline_audit_id = await session.scalar(select(func.max(AdminAuditLog.id))) or 0

    settings.retention_dry_run = True
    settings.scheduler_enabled = True
    settings.retention_outbox_days = 36500
    settings.retention_parse_cache_days = 36500
    settings.price_draft_retention_days = 36500
    settings.retention_job_runs_days = 36500
    try:
        old = datetime.now(UTC) - timedelta(days=90)
        async with factory() as session:
            session.add(
                WebhookInbox(
                    tg_update_id=marker,
                    payload={},
                    status="done",
                    processed_at=old,
                    created_at=old,
                )
            )
            await session.commit()
            await run_retention(session)

        async with factory() as fresh:
            kept = await fresh.scalar(
                select(WebhookInbox.id).where(WebhookInbox.tg_update_id == marker)
            )
            assert kept is not None
            audit = await fresh.scalar(
                select(AdminAuditLog)
                .where(
                    AdminAuditLog.action == "retention_run",
                    AdminAuditLog.id > baseline_audit_id,
                )
                .order_by(AdminAuditLog.id.desc())
            )
            assert audit is not None
            assert audit.new_state["dry_run"] is True
            assert audit.new_state["live_deletes"] is False

        settings.retention_dry_run = False
        async with factory() as session:
            await run_retention(session)

        async with factory() as fresh:
            deleted = await fresh.scalar(
                select(WebhookInbox.id).where(WebhookInbox.tg_update_id == marker)
            )
            assert deleted is None
            audit = await fresh.scalar(
                select(AdminAuditLog)
                .where(
                    AdminAuditLog.action == "retention_run",
                    AdminAuditLog.id > baseline_audit_id,
                )
                .order_by(AdminAuditLog.id.desc())
            )
            assert audit is not None
            assert audit.new_state["dry_run"] is False
            assert audit.new_state["live_deletes"] is True
            assert audit.new_state["deleted_inbox"] >= 1
    finally:
        for name, value in previous.items():
            setattr(settings, name, value)
        async with factory() as cleanup:
            await cleanup.execute(delete(WebhookInbox).where(WebhookInbox.tg_update_id == marker))
            await cleanup.execute(
                delete(AdminAuditLog).where(
                    AdminAuditLog.action == "retention_run",
                    AdminAuditLog.id > baseline_audit_id,
                )
            )
            await cleanup.commit()
