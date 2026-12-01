"""Acceptance: lifecycle in price-list-only mode (SUPPLIER_RFQ_ENABLED=false).

Scenario 1: approved draft → /ask → exactly one client price via outbox, zero
RFQ → deal from published selection → request closed.
Scenario 2: no usable price → open/unresolved with operator miss alert →
draft approved → employee lookup → published → deal.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    Deal,
    MessageKind,
    MessageOut,
    PriceListDraft,
    RequestPriceState,
    Supplier,
    TelegramOutbox,
)
from app.llm.client import set_llm_client
from app.services.deal_service import (
    DealNoPriceSourceError,
    create_deal_from_selection,
)
from app.services.first_price_publication_service import publish_price_list_price_safe
from app.services.request_service import create_request
from tests.conftest import MockLLMClient, MockTelegramClient
from tests.test_price_list_instant_answer import _approved_draft

pytestmark = pytest.mark.acceptance


@pytest.fixture
def instant_answer_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def _isolate_approved_drafts(db_session: AsyncSession) -> None:
    await db_session.execute(delete(PriceListDraft))
    await db_session.flush()


async def _create_iphone_request(
    db_session: AsyncSession,
    mock_llm: MockLLMClient,
    mock_telegram: MockTelegramClient,
    employee_id: int,
    group_chat_id: int,
):
    set_llm_client(mock_llm)
    try:
        return await create_request(
            db_session,
            group_chat_id=group_chat_id,
            employee_id=employee_id,
            source_text="iPhone 15 256GB Black",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)


@pytest.mark.asyncio
async def test_price_list_lifecycle_publishes_once_then_deal(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
    instant_answer_on: None,
) -> None:
    await _approved_draft(db_session)

    outcome = await _create_iphone_request(
        db_session, mock_llm, mock_telegram, seed_employee.id, seed_group_chat_id
    )
    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.price_state == RequestPriceState.published

    supplier_ids = {supplier.telegram_id for supplier in seed_suppliers}
    assert all(item[0] not in supplier_ids for item in mock_telegram.sent)
    assert (
        await db_session.scalars(
            select(MessageOut).where(
                MessageOut.kind == MessageKind.ask,
                MessageOut.request_id == request.id,
            )
        )
    ).all() == []

    outbox = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(outbox) == 1
    assert outbox[0].dedupe_key == f"request:{request.id}:price-list"
    assert outbox[0].text == "По вашему запросу\nЦена: 100500 ₽"

    deal = await create_deal_from_selection(db_session, request_id=request.id)
    assert deal.final_price == Decimal("100500.00")
    assert deal.selection_id is not None
    assert request.status.value == "closed"

    from app.services.deal_service import RequestNotOpenError

    # Заявка уже closed — повторная сделка отсекается проверкой статуса.
    with pytest.raises(RequestNotOpenError):
        await create_deal_from_selection(db_session, request_id=request.id)
    deals = await db_session.scalar(
        select(func.count()).select_from(Deal).where(Deal.request_id == request.id)
    )
    assert deals == 1


@pytest.mark.asyncio
async def test_price_list_lifecycle_miss_then_lookup_then_deal(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
    instant_answer_on: None,
) -> None:
    outcome = await _create_iphone_request(
        db_session, mock_llm, mock_telegram, seed_employee.id, seed_group_chat_id
    )
    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.price_state == RequestPriceState.unresolved
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all() == []
    supplier_ids = {supplier.telegram_id for supplier in seed_suppliers}
    assert all(item[0] not in supplier_ids for item in mock_telegram.sent)
    # Промах не молчит: операторам уходит алерт, сотруднику — сводка с причиной.
    assert any("[ALERT]" in item[1] for item in mock_telegram.sent)
    assert any("Цена в прайсе не найдена" in item[1] for item in mock_telegram.sent)

    with pytest.raises(DealNoPriceSourceError):
        await create_deal_from_selection(db_session, request_id=request.id)

    await _approved_draft(db_session)
    assert await publish_price_list_price_safe(db_session, request) is True
    assert request.price_state == RequestPriceState.published

    deal = await create_deal_from_selection(db_session, request_id=request.id)
    assert deal.final_price == Decimal("100500.00")
    assert request.status.value == "closed"
