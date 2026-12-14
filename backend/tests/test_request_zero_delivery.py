"""Поставщикский RFQ снят с runtime: заявка создаётся без рассылки."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import RequestStatus, Supplier
from app.handlers.request_status_callbacks import handle_request_status_callback
from app.services.request_service import create_request
from app.telegram.keyboards import CallbackData
from tests.conftest import MockTelegramClient

GROUP = -100888
LINE = "14 128GB Yellow iPhone"


@pytest.mark.asyncio
async def test_create_request_does_not_broadcast_rfq(
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers: list[Supplier],
    seed_markup_rules,
) -> None:
    telegram = MockTelegramClient()
    outcome = await create_request(
        db_session,
        group_chat_id=GROUP,
        employee_id=seed_employee.id,
        source_text=LINE,
        telegram=telegram,
    )
    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.status is RequestStatus.open
    assert all(
        "RFQ не доставлен" not in text and "не доставлено" not in text
        for _chat_id, text, _markup in telegram.sent
    )


@pytest.mark.asyncio
async def test_resend_callback_reports_rfq_removed(
    db_session: AsyncSession,
    seed_employee,
    seed_markup_rules,
) -> None:
    telegram = MockTelegramClient()
    outcome = await create_request(
        db_session,
        group_chat_id=GROUP,
        employee_id=seed_employee.id,
        source_text=LINE,
        telegram=telegram,
    )
    request = outcome.requests[0]
    data = CallbackData(namespace="reqstatus", action="resend", arg=request.id).encode()
    result = await handle_request_status_callback(
        db_session,
        {
            "id": "cb-resend",
            "from": {"id": seed_employee.telegram_id},
            "data": data,
            "message": {"chat": {"id": GROUP}},
        },
        telegram=telegram,
    )
    assert result == "ok"
    assert any(
        "отключена" in (ans or "").lower()
        for _qid, ans, _alert in telegram.answer_callbacks
    )


@pytest.mark.asyncio
async def test_outbox_mode_does_not_queue_supplier_rfq(
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers: list[Supplier],
    seed_markup_rules,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OUTBOX_DELIVERY_ENABLED", "true")
    get_settings.cache_clear()
    try:
        telegram = MockTelegramClient()
        outcome = await create_request(
            db_session,
            group_chat_id=GROUP,
            employee_id=seed_employee.id,
            source_text=LINE,
            telegram=telegram,
        )
        request = outcome.requests[0]
        assert outcome.sent_count == 0
        assert request.status is RequestStatus.open
        assert all("RFQ не доставлен" not in text for _, text, _ in telegram.sent)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_unknown_category_stays_open_without_delivery_card(
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers: list[Supplier],
    seed_markup_rules,
) -> None:
    telegram = MockTelegramClient()
    outcome = await create_request(
        db_session,
        group_chat_id=GROUP,
        employee_id=seed_employee.id,
        source_text="неизвестный товар без бренда",
        telegram=telegram,
    )
    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.status is RequestStatus.open
    assert all("RFQ не доставлен" not in text for _chat_id, text, _markup in telegram.sent)