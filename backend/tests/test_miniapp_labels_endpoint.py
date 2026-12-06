"""Подписи отдаются до входа: экран отказа не имеет права показать сырой ключ.

Фикстура без БД — маршрут читает только статический словарь ``labels``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import app
from app.miniapp import labels
from tests.miniapp_support import miniapp_client  # noqa: F401


@pytest_asyncio.fixture
async def anon_client() -> AsyncGenerator[AsyncClient, None]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_labels_serve_without_a_session(anon_client: AsyncClient) -> None:
    resp = await anon_client.get("/miniapp/labels")
    assert resp.status_code == 200
    body = resp.json()
    assert body["labels"] == labels.BOT_LABELS
    assert body["ui"]["denied_title"] == labels.UI_TEXTS["denied_title"]


async def test_labels_survive_the_kill_switch(
    anon_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без входа фраза «доступ закрыт» нужнее, чем молчаливый 403."""
    monkeypatch.setenv("MINIAPP_ENABLED", "false")
    get_settings.cache_clear()
    resp = await anon_client.get("/miniapp/labels")
    assert resp.status_code == 200


async def test_session_denial_leaves_labels_readable(
    miniapp_client: AsyncClient,  # noqa: F811
) -> None:
    denied = await miniapp_client.post("/miniapp/session", json={"init_data": "garbage"})
    assert denied.status_code == 403
    served = await miniapp_client.get("/miniapp/labels")
    assert served.status_code == 200
    assert served.json()["ui"]["error_title"]
