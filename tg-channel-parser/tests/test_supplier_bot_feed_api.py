"""Supplier-bot feed API stays on the token and does not open Telegram."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.supplier_bot.service import DuplicateSourceError
from tests.conftest import API_AUTH_TOKEN

_AUTH = {"Authorization": f"Bearer {API_AUTH_TOKEN}"}


def _body() -> dict[str, object]:
    return {
        "source_key": "supplier_one",
        "bot_username": "price_bot",
        "backend_supplier_id": 7,
        "scenario_version": "v3",
        "consent_ref": "consent-1",
        "approved_by": "owner",
        "approved_at": datetime(2026, 12, 1, tzinfo=UTC).isoformat(),
        "feed": {
            "business_tz": "Europe/Moscow",
            "expected_daily_time": "10:00",
            "window_minutes": 60,
            "min_parts": 1,
            "max_parts": 3,
            "max_age_hours": 20,
        },
    }


@pytest.mark.asyncio
async def test_create_source_requires_bearer_token(client: AsyncClient) -> None:
    response = await client.post("/internal/supplier-bot/sources", json=_body())
    assert response.status_code == 401


def test_patch_accepts_supplier_change() -> None:
    from app.api.routers.supplier_bot import FeedSourcePatch

    body = FeedSourcePatch.model_validate({"backend_supplier_id": 9, "archive": True})
    assert body.backend_supplier_id == 9
    assert body.archive is True


def test_blank_consent_is_stored_as_operator() -> None:
    from app.api.routers.supplier_bot import FeedSourceCreate

    body = _body()
    body["consent_ref"] = "   "
    assert FeedSourceCreate.model_validate(body).consent_ref == "operator"


@pytest.mark.asyncio
async def test_duplicate_source_is_conflict(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise DuplicateSourceError()

    monkeypatch.setattr("app.api.routers.supplier_bot.create_feed_source", fail)
    response = await client.post(
        "/internal/supplier-bot/sources",
        json=_body(),
        headers=_AUTH,
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "source_conflict"}


@pytest.mark.asyncio
async def test_snapshot_is_blocked_when_feed_is_disabled(client: AsyncClient) -> None:
    response = await client.post(
        "/internal/supplier-bot/feed/snapshot",
        json={"source_key": "supplier_one"},
        headers=_AUTH,
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "feed_disabled"}


def test_api_module_does_not_import_pyrogram() -> None:
    root = Path(__file__).resolve().parents[1]
    router = (root / "app" / "api" / "routers" / "supplier_bot.py").read_text(encoding="utf-8")
    service = (root / "app" / "supplier_bot" / "feed_service.py").read_text(encoding="utf-8")
    collect = (root / "app" / "supplier_bot" / "feed_collect.py").read_text(encoding="utf-8")
    for source in (router, service, collect):
        assert "pyrogram" not in source
        assert "send_message(" not in source
        assert "TELEGRAM_SESSION_STRING" not in source
