"""Request status card: counters, price ordering, and callback authorization."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ParsedItem,
    Quote,
    QuoteSource,
    RawPrice,
    Request,
    RequestPriceSelection,
    RequestStatus,
    Supplier,
)
from app.handlers.employee_home import show_deal_choices
from app.handlers.request_status_callbacks import handle_request_status_callback
from app.services.request_card_service import (
    render_admin_request_detail,
    render_all_prices,
    render_request_card,
)
from app.telegram.keyboards import CallbackData
from tests.conftest import MockTelegramClient


async def _request(session: AsyncSession, employee_id: int) -> Request:
    request = Request(
        group_chat_id=-1001,
        employee_id=employee_id,
        source_text="iPhone 17 Air 256GB Black",
        status=RequestStatus.awaiting_answers,
        requested_qty=1,
        normalized_json={"model": "17 Air", "qty": 1},
    )
    session.add(request)
    await session.flush()
    return request


@pytest.mark.asyncio
async def test_card_shows_counters_and_prices(
    db_session: AsyncSession, seed_employee, seed_suppliers: list[Supplier], seed_markup_rules
) -> None:
    request = await _request(db_session, seed_employee.id)
    db_session.add(
        Quote(
            request_id=request.id, supplier_id=seed_suppliers[0].id,
            price_initial=Decimal("91000"), source=QuoteSource.regex,
            confidence=0.9, available=True, price_final=Decimal("91500"),
        )
    )
    await db_session.flush()
    card = await render_request_card(db_session, request)
    assert "с ценой: 1" in card
    assert "91000" in card


@pytest.mark.asyncio
async def test_admin_detail_lists_supplier_purchase_price(
    db_session: AsyncSession, seed_employee, seed_suppliers: list[Supplier]
) -> None:
    request = await _request(db_session, seed_employee.id)
    request.status = RequestStatus.priced
    supplier = seed_suppliers[0]
    db_session.add(
        Quote(
            request_id=request.id,
            supplier_id=supplier.id,
            price_initial=Decimal("105100"),
            price_final=Decimal("110000"),
            source=QuoteSource.regex,
            confidence=0.9,
            available=True,
        )
    )
    await db_session.flush()

    detail = await render_admin_request_detail(
        db_session, request, status_label="есть цены"
    )
    assert "Статус: есть цены" in detail
    assert "Supplier One" in detail
    assert "105100" in detail
    assert "110000" not in detail

    empty = await _request(db_session, seed_employee.id)
    empty_detail = await render_admin_request_detail(
        db_session, empty, status_label="ждём ответы"
    )
    assert "Цен от поставщиков ещё нет" in empty_detail


@pytest.mark.asyncio
async def test_admin_detail_shows_published_purchase_source_and_sale(
    db_session: AsyncSession, seed_employee, seed_suppliers: list[Supplier]
) -> None:
    request = await _request(db_session, seed_employee.id)
    supplier = seed_suppliers[0]
    db_session.add(
        RequestPriceSelection(
            request_id=request.id,
            status="published",
            selected_supplier_id=supplier.id,
            purchase_unit_price=Decimal("80000.00"),
            client_unit_price=Decimal("85000.00"),
            selection_version=1,
        )
    )
    await db_session.flush()

    detail = await render_admin_request_detail(
        db_session, request, status_label="есть цены"
    )
    assert "Закуп: 80000.00 ₽, без наценки" in detail
    assert "От кого: Supplier One" in detail
    assert "Цена продажи: 85000.00 ₽" in detail
    assert "Цен от поставщиков ещё нет" not in detail

    telegram = MockTelegramClient()
    await show_deal_choices(
        db_session, telegram, 1, request, namespace="emp", message_id=None
    )
    text = telegram.sent[0][1]
    assert "Закуп: 80000.00 ₽, без наценки" in text
    assert "От кого: Supplier One" in text
    assert "Цена продажи: 85000.00 ₽" in text
    assert "по закупу" in text


@pytest.mark.asyncio
async def test_admin_detail_names_price_bot_or_channel(
    db_session: AsyncSession, seed_employee, seed_suppliers: list[Supplier]
) -> None:
    supplier = seed_suppliers[0]
    supplier.price_channel_username = "всего поМногу"
    request = await _request(db_session, seed_employee.id)
    request.normalized_json = {"price_list_sku_key": "macbook neo 13|512GB|blush||"}
    db_session.add(
        RequestPriceSelection(
            request_id=request.id,
            status="published",
            selected_supplier_id=supplier.id,
            purchase_unit_price=Decimal("72000.00"),
            client_unit_price=Decimal("73000.00"),
            selection_version=1,
        )
    )
    await db_session.flush()
    detail = await render_admin_request_detail(
        db_session, request, status_label="закрыта"
    )
    assert "От кого: @всего поМногу" in detail
    assert "Supplier One" not in detail

    raw = RawPrice(
        supplier_id=supplier.id,
        text="MacBook Neo 72000",
        content_hash=f"bot-origin-{request.id}",
        source="supplier_bot_feed",
        source_kind="supplier_bot_feed",
        source_key="vsegopomnogu_bot",
    )
    db_session.add(raw)
    await db_session.flush()
    db_session.add(
        ParsedItem(
            raw_price_id=raw.id,
            sku_key="macbook neo 13|512GB|blush||",
            price=Decimal("72000.00"),
            currency="RUB",
        )
    )
    await db_session.flush()
    detail = await render_admin_request_detail(
        db_session, request, status_label="закрыта"
    )
    assert "От кого: @vsegopomnogu_bot" in detail


@pytest.mark.asyncio
async def test_card_explains_rejected_quote(
    db_session: AsyncSession, seed_employee, seed_suppliers: list[Supplier]
) -> None:
    request = await _request(db_session, seed_employee.id)
    db_session.add(
        Quote(
            request_id=request.id,
            supplier_id=seed_suppliers[0].id,
            price_initial=Decimal("91000"),
            source=QuoteSource.regex,
            confidence=0.2,
            available=True,
        )
    )
    await db_session.flush()
    card = await render_request_card(db_session, request)
    assert "Не опубликовано" in card
    assert "низкая уверенность" in card


@pytest.mark.asyncio
async def test_all_prices_sorted_ascending(
    db_session: AsyncSession, seed_employee, seed_suppliers: list[Supplier]
) -> None:
    request = await _request(db_session, seed_employee.id)
    for supplier, price in (
        (seed_suppliers[0], Decimal("99000")),
        (seed_suppliers[1], Decimal("90000")),
    ):
        db_session.add(
            Quote(
                request_id=request.id, supplier_id=supplier.id, price_initial=price,
                source=QuoteSource.regex, confidence=0.9, available=True,
            )
        )
    await db_session.flush()
    text = await render_all_prices(db_session, request.id, page=0)
    assert text.index("90000") < text.index("99000")


@pytest.mark.asyncio
async def test_unauthorized_callback_rejected(db_session: AsyncSession) -> None:
    telegram = MockTelegramClient()
    data = CallbackData(namespace="reqstatus", action="refresh", arg=1).encode()
    result = await handle_request_status_callback(
        db_session,
        {"id": "cb1", "from": {"id": 999999}, "data": data, "message": {"chat": {"id": 1}}},
        telegram=telegram,
    )
    assert result == "ignored"
    assert telegram.answer_callbacks[0][1] == "Нет доступа"
