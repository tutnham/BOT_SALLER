"""Ответы мини-аппа не содержат кредов парсера, даже если парсер их отдаёт."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from app.db.models import Owner
from app.services import parser_client
from tests.miniapp_support import OWNER_TG_ID, login, miniapp_client  # noqa: F401

SECRET = "AAAA//very-secret-session-string"


@pytest.mark.asyncio
async def test_parser_status_does_not_echo_credentials(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_ready(*, http_client: Any = None) -> tuple[bool, dict[str, Any]]:
        return False, {
            "status": "no_runtime",
            "session_string": SECRET,
            "api_id": 123456,
            "api_hash": SECRET,
            "bot_token": SECRET,
            "auth": {"token": SECRET, "ok": True},
            "counters": {"pending": 3},
        }

    monkeypatch.setattr(parser_client, "fetch_parser_ready", fake_ready)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.get("/miniapp/price/parser-status")
    assert response.status_code == 200, response.text
    assert SECRET not in response.text
    body = response.json()
    assert body["details"]["status"] == "no_runtime"
    assert body["details"]["counters"] == {"pending": 3}
    assert body["details"]["auth"] == {"ok": True}
    assert set(body["details"]) == {"status", "auth", "counters"}


@pytest.mark.asyncio
async def test_supplier_bots_do_not_echo_credentials(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_bot_sources(*, http_client: Any = None) -> list[dict[str, Any]]:
        return [
            {
                "id": 1,
                "name": "Supplier Bot",
                "session_string": SECRET,
                "api_hash": SECRET,
                "webhook_secret": SECRET,
                "active": True,
            }
        ]

    monkeypatch.setenv("SUPPLIER_BOT_INGEST_ENABLED", "true")
    monkeypatch.setattr(parser_client, "list_bot_sources", fake_bot_sources)
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        await login(miniapp_client, OWNER_TG_ID)
        response = await miniapp_client.get("/miniapp/price/supplier-bots")
        assert response.status_code == 200, response.text
        assert SECRET not in response.text
        item = response.json()["items"][0]
        assert item["name"] == "Supplier Bot"
        assert item["active"] is True
    finally:
        get_settings.cache_clear()
