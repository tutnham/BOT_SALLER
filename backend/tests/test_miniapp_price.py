"""Mini App price workflow regressions. Run only in an isolated test database harness."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    AdminAuditLog,
    ClientGroup,
    PriceListDraft,
    PricePublishChannel,
    Supplier,
    TelegramOutbox,
)
from app.miniapp.routes import price as routes
from app.services import admin_service, parser_client, price_service
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    assign_group,
    login,
    miniapp_client,  # noqa: F401
)

pytestmark = pytest.mark.asyncio
REGISTRY_ID = 41
TELEGRAM_ID = -100777000777
ITEMS = [{"sku_key": "iphone|15|256", "title": "iPhone 15 256GB", "our_price": "90000.00", "currency": "RUB"}]


@pytest.fixture
def parser_channel(monkeypatch: pytest.MonkeyPatch) -> parser_client.ParserChannel:
    row = parser_client.ParserChannel(
        id=REGISTRY_ID, channel_id=TELEGRAM_ID, username="supplier_prices", title="Prices"
    )
    monkeypatch.setattr(parser_client, "list_channels", AsyncMock(return_value=[row]))
    monkeypatch.setattr(parser_client, "delete_channel", AsyncMock())
    return row


async def _draft(session: AsyncSession, **kwargs: Any) -> PriceListDraft:
    row = PriceListDraft(items=ITEMS, status="pending", **kwargs)
    session.add(row)
    await session.flush()
    return row


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/price/channels", None),
    ("POST", "/price/channels", {"channel": "@supplier_prices"}),
    ("DELETE", "/price/channels/41", None),
    ("POST", "/price/channels/41/supplier", {"supplier_id": 1}),
    ("DELETE", "/price/channels/41/supplier", None),
    ("GET", "/price/drafts", None),
    ("GET", "/price/drafts/1", None),
    ("POST", "/price/drafts/1/approve", None),
    ("POST", "/price/drafts/1/reject", None),
    ("POST", "/price/morning-price", None),
    ("GET", "/price/parser-status", None),
    ("GET", "/price/publish-channels", None),
    ("GET", "/price/supplier-bots", None),
    ("POST", "/price/supplier-bots/feed/collect", None),
])
async def test_price_management_requires_owner(
    miniapp_client, seed_employee, monkeypatch, method, path, body  # noqa: F811
) -> None:
    upstream = AsyncMock(side_effect=AssertionError("Unauthorized upstream call"))
    monkeypatch.setattr(parser_client, "_request", upstream)
    response = await miniapp_client.request(method, f"/miniapp{path}", json=body)
    assert response.status_code == 403
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.request(method, f"/miniapp{path}", json=body)
    assert response.status_code == 403
    upstream.assert_not_awaited()


async def test_registration_then_binding_uses_telegram_not_registry_id(
    miniapp_client, seed_owner, seed_suppliers, db_session, parser_channel, monkeypatch  # noqa: F811
) -> None:
    pending = parser_channel.model_copy(update={"status": "pending", "channel_id": None})
    monkeypatch.setattr(parser_client, "add_channel", AsyncMock(return_value=pending))
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post("/miniapp/price/channels", json={"channel": "@supplier_prices"})
    assert response.json()["requires_binding"] is True
    assert response.json()["id"] == REGISTRY_ID
    supplier = seed_suppliers[0]
    url = f"/miniapp/price/channels/{REGISTRY_ID}/supplier"
    response = await miniapp_client.post(url, json={"supplier_id": supplier.id})
    assert response.status_code == 200, response.text
    assert supplier.price_channel_id == TELEGRAM_ID
    assert response.json()["supplier_id"] == supplier.id
    body = (await miniapp_client.get("/miniapp/price/channels")).json()
    assert body["items"][0]["supplier_name"] == supplier.name
    assert body["items"][0]["supplier_id"] == supplier.id
    # Binding the same supplier again is safe; a second supplier must not steal it.
    assert (await miniapp_client.post(url, json={"supplier_id": supplier.id})).status_code == 200
    assert (await miniapp_client.post(url, json={"supplier_id": seed_suppliers[1].id})).status_code == 409
    response = await miniapp_client.delete(url)
    assert response.json()["unbound"] == 1
    assert supplier.price_channel_id is None
    assert supplier.price_channel_username is None
    assert supplier.last_price_sync_at is None
    assert (await miniapp_client.delete(url)).json()["unbound"] == 0


async def test_channel_binding_missing_and_pending(
    miniapp_client, seed_owner, seed_suppliers, parser_channel, monkeypatch  # noqa: F811
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    body = {"supplier_id": seed_suppliers[0].id}
    assert (await miniapp_client.post("/miniapp/price/channels/999/supplier", json=body)).status_code == 404
    assert (await miniapp_client.post(f"/miniapp/price/channels/{REGISTRY_ID}/supplier", json={"supplier_id": 999999})).status_code == 404
    parser_channel.status = "pending"
    assert (await miniapp_client.post(f"/miniapp/price/channels/{REGISTRY_ID}/supplier", json=body)).status_code == 409
    assert seed_suppliers[0].price_channel_id is None


async def test_delete_only_unbinds_after_confirmed_parser_success(
    miniapp_client, seed_owner, seed_suppliers, db_session, parser_channel, monkeypatch  # noqa: F811
) -> None:
    supplier = seed_suppliers[0]
    await admin_service.bind_supplier_price_channel(
        db_session, supplier_id=supplier.id, channel_id=TELEGRAM_ID, username="prices"
    )
    unbind = AsyncMock(wraps=admin_service.unbind_suppliers_by_price_channel)
    monkeypatch.setattr(admin_service, "unbind_suppliers_by_price_channel", unbind)
    remote = AsyncMock(side_effect=parser_client.ParserClientError("parser_transport_error"))
    monkeypatch.setattr(parser_client, "delete_channel", remote)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.delete(f"/miniapp/price/channels/{REGISTRY_ID}")
    assert response.status_code == 502
    assert supplier.price_channel_id == TELEGRAM_ID
    unbind.assert_not_awaited()
    remote.side_effect = None
    response = await miniapp_client.delete(f"/miniapp/price/channels/{REGISTRY_ID}")
    assert response.status_code == 200
    assert response.json()["outcome"] == "deleted"
    unbind.assert_awaited_once_with(db_session, TELEGRAM_ID)
    assert supplier.price_channel_id is None


async def test_delete_recovers_cleanup_after_remote_delete_and_db_failure(
    miniapp_client, seed_owner, seed_suppliers, db_session, parser_channel, monkeypatch  # noqa: F811
) -> None:
    supplier_id = seed_suppliers[0].id
    await admin_service.bind_supplier_price_channel(
        db_session, supplier_id=supplier_id, channel_id=TELEGRAM_ID, username="prices"
    )
    real_unbind = admin_service.unbind_suppliers_by_price_channel
    monkeypatch.setattr(admin_service, "unbind_suppliers_by_price_channel", AsyncMock(side_effect=SQLAlchemyError("private db credentials")))

    async def remove(_: int) -> None:
        monkeypatch.setattr(parser_client, "list_channels", AsyncMock(return_value=[]))

    monkeypatch.setattr(parser_client, "delete_channel", remove)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.delete(f"/miniapp/price/channels/{REGISTRY_ID}")
    assert response.status_code == 503
    assert response.json()["detail"]["outcome"] == "cleanup_pending"
    assert "private db credentials" not in response.text
    marker = await db_session.scalar(select(AdminAuditLog).where(AdminAuditLog.action == routes._DELETE_ACTION).order_by(AdminAuditLog.id.desc()))
    assert marker.new_state["telegram_channel_id"] == TELEGRAM_ID
    assert marker.new_state["outcome"] == "pending"
    monkeypatch.setattr(admin_service, "unbind_suppliers_by_price_channel", real_unbind)
    monkeypatch.setattr(parser_client, "delete_channel", AsyncMock(side_effect=parser_client.ParserClientError("parser_http_404", status_code=404)))
    response = await miniapp_client.delete(f"/miniapp/price/channels/{REGISTRY_ID}")
    assert response.status_code == 200
    assert response.json()["unbound"] == 1
    supplier = await db_session.get(Supplier, supplier_id)
    assert supplier.price_channel_id is None
    # A retry of the OLD registry ID must not undo a later re-registration/binding.
    await admin_service.bind_supplier_price_channel(db_session, supplier_id=supplier_id, channel_id=TELEGRAM_ID, username="new_registration")
    response = await miniapp_client.delete(f"/miniapp/price/channels/{REGISTRY_ID}")
    assert response.json()["outcome"] == "already_missing"
    assert supplier.price_channel_id == TELEGRAM_ID


async def test_delete_missing_channel_is_safe_without_guessing_telegram_id(
    miniapp_client, seed_owner, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(parser_client, "list_channels", AsyncMock(return_value=[]))
    remove = AsyncMock()
    monkeypatch.setattr(parser_client, "delete_channel", remove)
    await login(miniapp_client, OWNER_TG_ID)
    result = await miniapp_client.delete("/miniapp/price/channels/12345")
    assert result.status_code == 200
    assert result.json()["outcome"] == "already_missing"
    assert result.json()["cleanup_verified"] is False
    remove.assert_not_awaited()


@pytest.mark.parametrize("status", [400, 404, 409, 422, 503])
async def test_parser_errors_keep_stable_status_without_secret_body(
    miniapp_client, seed_owner, monkeypatch, status  # noqa: F811
) -> None:
    monkeypatch.setattr(parser_client, "add_channel", AsyncMock(side_effect=parser_client.ParserClientError(
        f"parser_http_{status}", status_code=status, detail="postgresql://user:password@private/db"
    )))
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post("/miniapp/price/channels", json={"channel": "@test_prices"})
    assert response.status_code == (502 if status == 503 else status)
    assert "password" not in response.text and "private" not in response.text


async def test_draft_list_preview_and_legacy_publication_targets(
    miniapp_client, seed_owner, db_session, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(get_settings(), "price_publish_chat_ids", "-100777123")
    first = await _draft(db_session)
    latest = await _draft(db_session, review_sources=[{
        "sku_key": ITEMS[0]["sku_key"], "title": ITEMS[0]["title"],
        "our_price": "90000.00", "purchase": "80000.00", "markup": "10000.00",
        "channel": "supplier_prices",
    }])
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.get("/miniapp/price/drafts?limit=1&offset=0")
    assert response.json()["has_more"] is True
    assert response.json()["items"][0]["id"] == latest.id
    assert response.json()["items"][0]["item_count"] == 1
    assert response.json()["items"][0]["created_at"]
    second = (await miniapp_client.get("/miniapp/price/drafts?limit=1&offset=1")).json()
    assert second["has_more"] is False and second["items"][0]["id"] == first.id
    response = await miniapp_client.get(f"/miniapp/price/drafts/{latest.id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["items"] == ITEMS
    assert body["review_sources"][0]["purchase"] == "80000.00"
    assert body["changes_text"] == await price_service.draft_change_block(db_session, latest)
    assert {"chat_id": -100777123, "title": "-100777123"} in body["publication_targets"]
    assert body["can_approve"] is False and body["can_reject"] is False
    target = await db_session.scalar(select(PricePublishChannel).where(PricePublishChannel.chat_id == -100777123))
    assert target is not None and target.source == "env"
    channels = (await miniapp_client.get("/miniapp/price/publish-channels")).json()["items"]
    assert any(row["chat_id"] == -100777123 for row in channels)
    assert (await miniapp_client.get("/miniapp/price/drafts/999999")).status_code == 404
    assert (await miniapp_client.get("/miniapp/price/drafts?limit=0")).status_code == 422


async def test_approve_exact_id_queues_once_and_replays_requests(
    miniapp_client, seed_owner, db_session, monkeypatch  # noqa: F811
) -> None:
    from app.services import first_price_publication_service

    monkeypatch.setattr(get_settings(), "price_publish_via_outbox", True)
    monkeypatch.setattr(get_settings(), "client_price_inline_delivery", True)
    monkeypatch.setattr(get_settings(), "price_publish_chat_ids", "-100777123")
    replay = AsyncMock(return_value={})
    monkeypatch.setattr(first_price_publication_service, "replay_unresolved_price_list_requests", replay)
    selected = await _draft(db_session)
    newer = await _draft(db_session)
    await login(miniapp_client, OWNER_TG_ID)
    url = f"/miniapp/price/drafts/{selected.id}/approve"
    response = await miniapp_client.post(url)
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "approved_queued"
    await db_session.refresh(selected)
    await db_session.refresh(newer)
    assert selected.status == "approved"
    assert selected.approved_by_telegram_id == OWNER_TG_ID
    assert newer.status == "pending"  # exact ID, not approve-latest or supersede-all
    response = await miniapp_client.post(url)
    assert response.status_code == 409
    assert response.json()["outcome"] == "already_processed"
    outbox = list((await db_session.scalars(select(TelegramOutbox).where(TelegramOutbox.kind == "price_publish"))).all())
    assert len(outbox) == 1
    assert outbox[0].dedupe_key == price_service.price_publish_dedupe_key(selected.id, -100777123)
    assert outbox[0].status == "pending"
    replay.assert_awaited_once()


@pytest.mark.parametrize(("outcome", "status"), [
    ("not_found", 404), ("already_processed", 409), ("delivery_unavailable", 409),
    ("approved_partial", 200), ("unexpected", 502),
])
async def test_approve_service_outcomes_are_not_false_success(
    miniapp_client, seed_owner, monkeypatch, outcome, status  # noqa: F811
) -> None:
    approve = AsyncMock(return_value=outcome)
    monkeypatch.setattr(price_service, "approve_price_draft", approve)
    commit = AsyncMock(wraps=routes.commit_or_flush)
    monkeypatch.setattr(routes, "commit_or_flush", commit)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post("/miniapp/price/drafts/17/approve")
    assert response.status_code == status
    assert response.json()["outcome"] == outcome
    assert approve.await_args.kwargs["draft_id"] == 17
    commit.assert_awaited_once()


async def test_reject_is_atomic_and_missing_is_404(
    miniapp_client, seed_owner, db_session  # noqa: F811
) -> None:
    draft = await _draft(db_session)
    await login(miniapp_client, OWNER_TG_ID)
    url = f"/miniapp/price/drafts/{draft.id}/reject"
    response = await miniapp_client.post(url)
    assert response.status_code == 200
    assert response.json()["outcome"] == "rejected"
    await db_session.refresh(draft)
    assert draft.status == "rejected"
    response = await miniapp_client.post(url)
    assert response.status_code == 409 and response.json()["outcome"] == "already_processed"
    assert (await miniapp_client.post("/miniapp/price/drafts/999999/reject")).status_code == 404


async def test_employee_current_uses_only_approved_client_prices_and_age_policy(
    miniapp_client, seed_employee, seed_owner, db_session  # noqa: F811
) -> None:
    approved = PriceListDraft(
        items=[{**ITEMS[0], "purchase": "80000.00", "supplier_id": 123, "channel": "private_source"}],
        review_sources=[{"purchase": "80000.00", "channel": "private_source"}],
        status="approved", approved_at=datetime.now(UTC),
    )
    db_session.add(approved)
    await _draft(db_session)  # newer pending must not become the current price
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.get("/miniapp/price/current")
    assert response.status_code == 200
    assert response.json()["draft"]["id"] == approved.id
    assert response.json()["items"] == ITEMS
    assert "80000" not in response.text and "private_source" not in response.text
    assert "review_sources" not in response.json()
    approved.approved_at = datetime.now(UTC) - timedelta(hours=1000)
    await db_session.flush()
    response = await miniapp_client.get("/miniapp/price/current")
    assert response.json()["stale"] is False
    assert response.json()["items"] == ITEMS
    await login(miniapp_client, OWNER_TG_ID)
    body = (await miniapp_client.get("/miniapp/price/current")).json()
    assert body["stale"] is False and body["review_sources"][0]["purchase"] == "80000.00"


@pytest.mark.parametrize("complete", [True, False])
async def test_morning_backfill_runs_inside_lock_and_blocks_incomplete_build(
    miniapp_client, seed_owner, seed_suppliers, db_session, monkeypatch, complete  # noqa: F811
) -> None:
    from app import jobs

    await admin_service.bind_supplier_price_channel(
        db_session, supplier_id=seed_suppliers[0].id, channel_id=TELEGRAM_ID, username="prices"
    )
    locked = False

    async def history(channel_id: int, **kwargs: Any) -> str:
        assert locked
        assert channel_id == TELEGRAM_ID
        assert kwargs["history_limit"] == parser_client.MANUAL_CHANNEL_HISTORY_LIMIT
        return "processed" if complete else "processing"

    async def run_locked(session, name, runner):
        nonlocal locked
        assert name == "morning-price"
        locked = True
        try:
            return await runner(session, object())
        finally:
            locked = False

    monkeypatch.setattr(parser_client, "sync_channel_history", history)
    monkeypatch.setattr(routes, "_run_locked", run_locked)
    job = AsyncMock(return_value={"status": "ok", "draft_id": 9, "items": 1})
    monkeypatch.setattr(jobs, "run_morning_price", job)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post("/miniapp/price/morning-price")
    assert response.status_code == 200
    if complete:
        assert job.await_args.kwargs["full_history"] is True
        assert response.json()["result"]["draft_id"] == 9
    else:
        job.assert_not_awaited()
        assert response.json()["result"]["reason"] == ["backfill_incomplete"]


async def test_parser_ready_preserves_503_reasons_not_unreachable(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "parser_api_url", "http://parser.test")
    monkeypatch.setattr(parser_client.asyncio, "sleep", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={
            "status": "not_ready", "db": "ok", "schema": "mismatch", "reasons": ["schema", "runtime"],
            "token": "private-secret", "error_text": "postgres://user:private-secret@host/db",
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ready, details = await parser_client.fetch_parser_ready(http_client=client)
    assert ready is False
    assert details["status"] == "not_ready"
    assert details["reasons"] == ["schema", "runtime"]
    assert details["http_status"] == 503 and details["stale"] is True
    assert "private-secret" not in str(details)


async def test_parser_status_shows_stale_details(
    miniapp_client, seed_owner, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(parser_client, "fetch_parser_ready", AsyncMock(return_value=(False, {
        "status": "not_ready", "reasons": ["runtime"], "error_text": "runtime", "stale": True,
    })))
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.get("/miniapp/price/parser-status")
    assert response.status_code == 200
    assert response.json()["ready"] is False
    assert response.json()["stale"] is True
    assert response.json()["error_text"] == "runtime"


async def test_supplier_bots_controlled_failure_and_feed_only_collect(
    miniapp_client, seed_owner, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    monkeypatch.setattr(parser_client, "list_bot_sources", AsyncMock(side_effect=parser_client.ParserClientError("parser_http_503", status_code=503)))
    snapshot = AsyncMock(return_value={"status": "pending"})
    monkeypatch.setattr(parser_client, "request_feed_snapshot", snapshot)
    click = AsyncMock(side_effect=AssertionError("Arbitrary clicks are forbidden"))
    monkeypatch.setattr(parser_client, "post_bot_click", click)
    await login(miniapp_client, OWNER_TG_ID)
    assert (await miniapp_client.get("/miniapp/price/supplier-bots")).status_code == 502
    response = await miniapp_client.post("/miniapp/price/supplier-bots/supplier_feed/collect")
    assert response.status_code == 202 and response.json()["outcome"] == "pending"
    snapshot.assert_awaited_once_with(source_key="supplier_feed")
    snapshot.side_effect = parser_client.ParserClientError("parser_http_409", status_code=409, detail="feed_disabled")
    assert (await miniapp_client.post("/miniapp/price/supplier-bots/supplier_feed/collect")).status_code == 409
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", False)
    snapshot.reset_mock()
    assert (await miniapp_client.post("/miniapp/price/supplier-bots/supplier_feed/collect")).status_code == 409
    snapshot.assert_not_awaited()
    click.assert_not_awaited()


async def test_only_owner_can_write_supplier_bots(
    miniapp_client, seed_employee, monkeypatch  # noqa: F811
) -> None:
    """Правка источника — владелец: сотрудник не должен менять привязку лент."""
    patch = AsyncMock(return_value={"source_key": "supplier_feed"})
    resolve = AsyncMock(return_value={"source_key": "supplier_feed"})
    monkeypatch.setattr(parser_client, "patch_bot_source", patch)
    monkeypatch.setattr(parser_client, "resolve_bot_peer", resolve)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    assert (await miniapp_client.get("/miniapp/price/supplier-bots/supplier_feed")).status_code == 403
    assert (await miniapp_client.patch(
        "/miniapp/price/supplier-bots/supplier_feed", json={"enabled": False}
    )).status_code == 403
    assert (await miniapp_client.post(
        "/miniapp/price/supplier-bots/supplier_feed/resolve-peer"
    )).status_code == 403
    patch.assert_not_awaited()
    resolve.assert_not_awaited()


async def test_patch_supplier_bot_maps_parser_error_and_rejects_unknown_field(
    miniapp_client, seed_owner, monkeypatch  # noqa: F811
) -> None:
    patch = AsyncMock(side_effect=parser_client.ParserClientError(
        "parser_http_409", status_code=409, detail="source_conflict"
    ))
    monkeypatch.setattr(parser_client, "patch_bot_source", patch)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.patch(
        "/miniapp/price/supplier-bots/supplier_feed", json={"enabled": True}
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "source_conflict"
    assert patch.await_args.args == ("supplier_feed", {"enabled": True})
    empty = await miniapp_client.patch("/miniapp/price/supplier-bots/supplier_feed", json={})
    assert empty.status_code == 422
    foreign = await miniapp_client.patch(
        "/miniapp/price/supplier-bots/supplier_feed", json={"feed": {"limit": 1}}
    )
    assert foreign.status_code == 422


async def test_patch_supplier_bot_mirrors_binding_and_audits(
    miniapp_client, seed_owner, seed_suppliers, db_session, monkeypatch  # noqa: F811
) -> None:
    remote = {
        "source_key": "supplier_feed", "backend_supplier_id": seed_suppliers[0].id,
        "bot_peer_id": 555000111, "enabled": True, "peer_resolve_state": "resolved",
    }
    monkeypatch.setattr(parser_client, "patch_bot_source", AsyncMock(return_value=remote))
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.patch(
        "/miniapp/price/supplier-bots/supplier_feed",
        json={"backend_supplier_id": seed_suppliers[0].id},
    )
    assert response.status_code == 200, response.text
    assert seed_suppliers[0].bot_source_key == "supplier_feed"
    assert seed_suppliers[0].bot_peer_id == 555000111
    assert seed_suppliers[0].bot_enabled is True
    audit = (await db_session.execute(
        select(AdminAuditLog).where(AdminAuditLog.action == "miniapp_supplier_bot_patch")
    )).scalars().all()
    assert [row.entity_id for row in audit] == ["supplier_feed"]


async def test_resolve_peer_uses_source_key(
    miniapp_client, seed_owner, monkeypatch  # noqa: F811
) -> None:
    resolve = AsyncMock(return_value={
        "source_key": "supplier_feed", "backend_supplier_id": None,
        "bot_peer_id": 777, "enabled": True, "peer_resolve_state": "resolved",
    })
    monkeypatch.setattr(parser_client, "resolve_bot_peer", resolve)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post("/miniapp/price/supplier-bots/supplier_feed/resolve-peer")
    assert response.status_code == 200, response.text
    resolve.assert_awaited_once_with(source_key="supplier_feed")
    assert response.json()["source"]["peer_resolve_state"] == "resolved"


async def test_supplier_bots_listed_when_ingest_disabled(
    miniapp_client, seed_owner, db_session, monkeypatch  # noqa: F811
) -> None:
    """Выключенный приём не равен пустому экрану: владелец видит привязку и причину."""
    rows = [{"source_key": "supplier_feed", "bot_title": "Price Bot", "enabled": True}]
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", False)
    monkeypatch.setattr(parser_client, "list_bot_sources", AsyncMock(return_value=rows))
    await login(miniapp_client, OWNER_TG_ID)
    data = (await miniapp_client.get("/miniapp/price/supplier-bots")).json()
    assert data["disabled"] is True and data["items"] == rows
    assert "local_only" not in data

    monkeypatch.setattr(parser_client, "list_bot_sources", AsyncMock(
        side_effect=parser_client.ParserClientError("parser_transport_error")))
    db_session.add(Supplier(telegram_id=200200299, name="Bound bot", active=True, dm_ok=False,
                            bot_source_key="local_feed", bot_peer_id=4242, bot_enabled=True))
    await db_session.flush()
    fallback = (await miniapp_client.get("/miniapp/price/supplier-bots")).json()
    assert fallback["disabled"] is True and fallback["local_only"] is True
    assert [item["source_key"] for item in fallback["items"]] == ["local_feed"]
    assert fallback["items"][0]["backend_supplier_id"]


async def test_group_picker_requires_assignment_not_history_and_owner_sees_all_active(
    miniapp_client, seed_employee, seed_owner, db_session  # noqa: F811
) -> None:
    assigned = ClientGroup(chat_id=-1007771, title="New assigned client", active=True)
    inactive = ClientGroup(chat_id=-1007772, title="Assigned inactive client", active=False)
    unassigned = ClientGroup(chat_id=-1007773, title="New unassigned client", active=True)
    db_session.add_all([assigned, inactive, unassigned])
    await db_session.flush()
    await assign_group(db_session, seed_employee.id, assigned.id)
    await assign_group(db_session, seed_employee.id, inactive.id)
    # Neither assigned nor unassigned groups have any request history.
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.get("/miniapp/groups")
    assert response.status_code == 200
    assert {row["chat_id"] for row in response.json()["items"]} == {assigned.chat_id}
    assert all(row["active"] is True for row in response.json()["items"])

    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.get("/miniapp/groups")
    assert response.status_code == 200
    assert {row["chat_id"] for row in response.json()["items"]} == {
        assigned.chat_id, unassigned.chat_id,
    }
    assert all(row["active"] is True for row in response.json()["items"])


async def test_pending_supplier_binding_without_rfq_gate(
    miniapp_client, seed_owner, monkeypatch  # noqa: F811
) -> None:
    bind = AsyncMock()
    monkeypatch.setattr(admin_service, "bind_pending_chat_as_supplier", bind)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post(
        "/miniapp/pending-chats/-100777/supplier", json={"supplier_id": 1}
    )
    assert response.status_code == 200
    bind.assert_awaited_once()
