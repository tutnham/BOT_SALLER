"""Периодическая синхронизация каналов: дайджест изменений и кнопка пересборки."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.price_refresh_service import (
    price_diff_lines,
    price_fingerprint,
    run_price_sync,
    send_price_changed_digest,
)
from tests.conftest import MockTelegramClient

ITEMS_A = [{"sku_key": "s1", "title": "iPhone 15", "our_price": "100500"}]
ITEMS_A_CHANGED = [{"sku_key": "s1", "title": "iPhone 15", "our_price": "101000"}]
ITEMS_AB = [
    {"sku_key": "s1", "title": "iPhone 15", "our_price": "100500"},
    {"sku_key": "s2", "title": "iPhone 16", "our_price": "90000"},
]


def test_fingerprint_ignores_order_and_empty() -> None:
    assert price_fingerprint(ITEMS_A) == price_fingerprint(list(reversed(ITEMS_A)))
    assert price_fingerprint(ITEMS_A) != price_fingerprint(ITEMS_A_CHANGED)
    assert price_fingerprint(ITEMS_A) != price_fingerprint(ITEMS_AB)
    assert price_fingerprint([]) == price_fingerprint(None)


def test_diff_lines_change_and_new() -> None:
    lines = price_diff_lines(ITEMS_A_CHANGED, ITEMS_A)
    assert lines == ["• iPhone 15 — 101000 ₽ (было 100500)"]

    lines = price_diff_lines(ITEMS_AB, ITEMS_A)
    assert lines == ["• iPhone 16 — 90000 ₽ (новая позиция)"]

    assert price_diff_lines(ITEMS_A, ITEMS_A) == []


def test_diff_lines_without_approved_draft() -> None:
    lines = price_diff_lines(ITEMS_A, None)
    assert lines == ["• iPhone 15 — 100500 ₽ (нет утверждённого прайса)"]


@pytest.mark.asyncio
async def test_digest_sent_once_per_fingerprint(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
) -> None:
    sent = await send_price_changed_digest(
        db_session,
        mock_telegram,
        draft_items=ITEMS_A_CHANGED,
        approved_items=ITEMS_A,
    )
    assert sent is True
    assert len(mock_telegram.sent) == 1
    chat_id, text, markup = mock_telegram.sent[0]
    assert chat_id == -1001111111111
    assert "было 100500" in text
    assert "price:rebuild" in repr(markup)

    again = await send_price_changed_digest(
        db_session,
        mock_telegram,
        draft_items=ITEMS_A_CHANGED,
        approved_items=ITEMS_A,
    )
    assert again is False
    assert len(mock_telegram.sent) == 1

    other = await send_price_changed_digest(
        db_session,
        mock_telegram,
        draft_items=ITEMS_AB,
        approved_items=ITEMS_A,
    )
    assert other is True
    assert len(mock_telegram.sent) == 2


@pytest.mark.asyncio
async def test_sync_disabled_at_zero_interval(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRICE_SYNC_INTERVAL_MINUTES", "0")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        result = await run_price_sync(db_session, mock_telegram)
    finally:
        get_settings.cache_clear()
    assert result == {"status": "skipped", "reason": "sync_disabled"}
    assert mock_telegram.sent == []


@pytest.mark.asyncio
async def test_sync_without_channels_stays_silent(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
) -> None:
    result = await run_price_sync(db_session, mock_telegram)

    assert result["status"] == "ok"
    assert result["changed"] is False
    assert result["items"] == 0
    assert mock_telegram.sent == []


@pytest.mark.asyncio
async def test_rebuild_callback_starts_morning_price(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.handlers.price_approval as price_approval
    from app.handlers.price_approval import handle_price_callback

    monkeypatch.setattr(price_approval, "get_telegram_client", lambda: mock_telegram)

    callback: dict[str, Any] = {
        "id": "cb-rebuild-1",
        "from": {"id": seed_employee_telegram_id},
        "data": "price:rebuild:0:0",
        "message": {"chat": {"id": -100333}, "message_id": 55},
    }
    assert await handle_price_callback(db_session, callback) == "ok"

    assert any("Сбор прайса запущен" in text for *_, text, _ in mock_telegram.edited)


def test_price_sync_job_spec_present_by_default() -> None:
    from app.config import get_settings
    from app.scheduler import build_job_specs

    names = {spec.job_id for spec in build_job_specs(get_settings())}
    assert "price_sync" in names
    cron = next(spec.cron for spec in build_job_specs(get_settings()) if spec.job_id == "price_sync")
    assert cron == "*/30 12-20 * * *"


def test_price_sync_job_spec_absent_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import get_settings
    from app.scheduler import build_job_specs

    monkeypatch.setenv("PRICE_SYNC_INTERVAL_MINUTES", "0")
    get_settings.cache_clear()
    try:
        names = {spec.job_id for spec in build_job_specs(get_settings())}
    finally:
        get_settings.cache_clear()
    assert "price_sync" not in names
