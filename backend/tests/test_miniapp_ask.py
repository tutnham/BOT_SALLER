"""POST /conversations/{id}/ask — тот же /ask, что в клиентской группе."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import MiniAppSubmission, Request
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    assign_group,
    init_data,
    miniapp_client,  # noqa: F401
)


async def _login(client: AsyncClient, tg_id: int = EMPLOYEE_TG_ID) -> None:
    response = await client.post(
        "/miniapp/session", json={"init_data": init_data(tg_id)}
    )
    assert response.status_code == 200, response.text


async def test_ask_forbidden_for_unassigned_employee(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_client_group,
    seed_employee,
) -> None:
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/ask",
        json={"text": "iPhone 15", "dedupe_key": "k-forbidden"},
    )
    assert response.status_code == 403


async def test_ask_conflict_when_group_inactive(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
) -> None:
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    seed_client_group.active = False
    await db_session.flush()
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/ask",
        json={"text": "iPhone 15", "dedupe_key": "k-inactive"},
    )
    assert response.status_code == 409


async def test_ask_returns_bot_text_and_idempotent(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await _login(miniapp_client)
    body = {"text": "iPhone 15 256GB Black", "dedupe_key": "ask-once"}
    first = await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/ask",
        json=body,
    )
    assert first.status_code == 200, first.text
    payload = first.json()
    assert "bot_text" in payload
    assert isinstance(payload["bot_text"], str)
    assert payload["bot_text"]
    count_after_first = await db_session.scalar(select(func.count()).select_from(Request))
    second = await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/ask",
        json=body,
    )
    assert second.status_code == 200
    assert second.json() == payload
    count_after_second = await db_session.scalar(select(func.count()).select_from(Request))
    assert count_after_second == count_after_first
    assert mock_telegram.sent


async def test_ask_dedupe_conflict_on_text_change(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await _login(miniapp_client)
    await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/ask",
        json={"text": "SKU-A", "dedupe_key": "same-key"},
    )
    response = await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/ask",
        json={"text": "SKU-B", "dedupe_key": "same-key"},
    )
    assert response.status_code == 409
    row = await db_session.scalar(
        select(MiniAppSubmission).where(MiniAppSubmission.idempotency_key == "same-key")
    )
    assert row is not None