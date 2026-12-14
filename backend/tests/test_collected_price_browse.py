"""Кнопка «Собранные цены»: утверждённый прайс по категориям."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Employee, Owner, PriceListDraft
from app.handlers.admin_menu import handle_admin_callback
from app.handlers.employee_home import handle_employee_callback
from app.services.price_service import (
    COLLECTED_PRICES_EMPTY,
    paginate_collected_lines,
    send_collected_prices,
)
from app.telegram.client import set_telegram_client
from app.telegram.keyboards import CallbackData
from tests.conftest import MockTelegramClient

_ITEMS = [
    {"title": "iPhone 15 256GB Black", "our_price": "110000", "purchase": "100000"},
    {"title": "AirPods Pro", "our_price": "5000", "purchase": "4000"},
]


def _labels(markup: dict | None) -> list[str]:
    if not markup:
        return []
    return [button["text"] for row in markup["inline_keyboard"] for button in row]


def _namespaces(markup: dict | None) -> set[str]:
    if not markup:
        return set()
    return {
        button["callback_data"].split(":", 1)[0]
        for row in markup["inline_keyboard"]
        for button in row
    }


def test_paginate_collected_lines_splits_on_limit() -> None:
    first, index, count = paginate_collected_lines(["a" * 40, "b" * 40], 0, limit=50)
    second, _, _ = paginate_collected_lines(["a" * 40, "b" * 40], 1, limit=50)
    assert count == 2
    assert index == 0
    assert "a" in first and "b" not in first
    assert "b" in second and "a" not in second


@pytest.mark.asyncio
async def test_collected_prices_empty(db_session: AsyncSession) -> None:
    telegram = MockTelegramClient()
    await send_collected_prices(db_session, telegram, 1)
    assert telegram.sent[0][1] == COLLECTED_PRICES_EMPTY


@pytest.mark.asyncio
async def test_collected_prices_ignore_pending_draft(db_session: AsyncSession) -> None:
    db_session.add(PriceListDraft(items=_ITEMS, status="pending"))
    await db_session.flush()
    telegram = MockTelegramClient()
    await send_collected_prices(db_session, telegram, 1)
    assert telegram.sent[0][1] == COLLECTED_PRICES_EMPTY
    assert "iPhone" not in telegram.sent[0][1]


@pytest.mark.asyncio
async def test_collected_prices_categories_hide_empty(db_session: AsyncSession) -> None:
    db_session.add(
        PriceListDraft(items=_ITEMS, status="approved", approved_at=datetime.now(UTC))
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    before = await db_session.scalar(select(func.count()).select_from(PriceListDraft))
    await send_collected_prices(db_session, telegram, 1, namespace="admin")
    after = await db_session.scalar(select(func.count()).select_from(PriceListDraft))
    assert before == after
    labels = _labels(telegram.sent[0][2])
    assert labels == ["iPhone", "AirPods"]
    assert _namespaces(telegram.sent[0][2]) == {"admin"}
    assert "100000" not in telegram.sent[0][1]


@pytest.mark.asyncio
async def test_category_screen_hides_other_family_and_purchase(
    db_session: AsyncSession,
) -> None:
    db_session.add(
        PriceListDraft(items=_ITEMS, status="approved", approved_at=datetime.now(UTC))
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    await send_collected_prices(
        db_session,
        telegram,
        7,
        namespace="emp",
        message_id=15,
        category_arg=4,
    )
    assert telegram.sent == []
    _chat, message_id, text, markup = telegram.edited[0]
    assert message_id == 15
    assert "AirPods" in text
    assert "iPhone" not in text
    assert "4 000" not in text
    assert "100 000" not in text
    assert "5 000" not in text
    assert _labels(markup) == ["Pro", "К категориям"]
    assert _namespaces(markup) == {"emp"}
    await send_collected_prices(
        db_session, telegram, 7, namespace="emp", path="airpods~Pro"
    )
    leaf = telegram.sent[-1][1]
    assert "AirPods Pro — 5 000 ₽" in leaf
    assert "iPhone" not in leaf
    assert "4 000" not in leaf


@pytest.mark.asyncio
async def test_stale_approved_price_has_no_items(db_session: AsyncSession) -> None:
    db_session.add(
        PriceListDraft(
            items=_ITEMS,
            status="approved",
            approved_at=datetime.now(UTC) - timedelta(hours=27),
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    await send_collected_prices(db_session, telegram, 1)
    text = telegram.sent[0][1]
    assert "нельзя отдавать" not in text
    labels = _labels(telegram.sent[0][2])
    assert labels == ["iPhone", "AirPods"]


@pytest.mark.asyncio
async def test_employee_collected_prices_show_markup(
    db_session: AsyncSession,
    seed_employee: Employee,
    seed_markup_rules,
) -> None:
    db_session.add(
        PriceListDraft(
            items=[
                {
                    "sku_key": "plain",
                    "title": "iPhone 15 128",
                    "our_price": "70000.00",
                },
                {
                    "sku_key": "marked",
                    "title": "iPhone 15 256",
                    "our_price": "70500.00",
                },
            ],
            review_sources=[
                {
                    "sku_key": "plain",
                    "purchase": "70000.00",
                    "markup": "0.00",
                    "channel": "Альфа",
                    "alt_channel": "Гамма",
                    "alt_purchase": "65000.00",
                },
                {
                    "sku_key": "marked",
                    "purchase": "70000.00",
                    "markup": "500.00",
                    "channel": "Бета",
                },
            ],
            status="approved",
            approved_at=datetime.now(UTC),
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    await handle_employee_callback(
        db_session,
        {
            "id": "cb-emp-markup",
            "from": {"id": seed_employee.telegram_id},
            "message": {
                "message_id": 30,
                "chat": {"id": seed_employee.telegram_id},
            },
            "data": CallbackData(namespace="emp", action="price_cat", arg=1).encode(),
        },
        telegram=telegram,
    )
    assert "15" in _labels(telegram.edited[0][3])
    assert "70 500" not in telegram.edited[0][2]
    await handle_employee_callback(
        db_session,
        {
            "id": "cb-emp-markup-leaf",
            "from": {"id": seed_employee.telegram_id},
            "message": {
                "message_id": 31,
                "chat": {"id": seed_employee.telegram_id},
            },
            "data": "emp:price_step:iphone~15:0",
        },
        telegram=telegram,
    )
    text = telegram.edited[-1][2]
    assert "iPhone 15 128 — Альфа, закуп 70 000 ₽, дешевле: 65 000 ₽ — Гамма, с наценкой 70 500 ₽" in text
    assert "iPhone 15 256 — Бета, закуп 70 000 ₽, с наценкой 70 500 ₽" in text
    assert "71 000" not in text


@pytest.mark.asyncio
async def test_owner_and_employee_callbacks_use_own_namespace(
    db_session: AsyncSession,
    seed_owner: Owner,
    seed_employee: Employee,
) -> None:
    db_session.add(
        PriceListDraft(items=_ITEMS, status="approved", approved_at=datetime.now(UTC))
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    set_telegram_client(telegram)
    try:
        await handle_admin_callback(
            db_session,
            {
                "id": "cb-owner",
                "from": {"id": seed_owner.telegram_id},
                "message": {
                    "message_id": 21,
                    "chat": {"id": seed_owner.telegram_id},
                },
                "data": CallbackData(namespace="admin", action="collected_prices").encode(),
            },
        )
    finally:
        set_telegram_client(None)
    assert _namespaces(telegram.edited[0][3]) == {"admin"}

    employee_telegram = MockTelegramClient()
    await handle_employee_callback(
        db_session,
        {
            "id": "cb-emp",
            "from": {"id": seed_employee.telegram_id},
            "message": {
                "message_id": 22,
                "chat": {"id": seed_employee.telegram_id},
            },
            "data": CallbackData(namespace="emp", action="price_cat", arg=1).encode(),
        },
        telegram=employee_telegram,
    )
    assert "15" in _labels(employee_telegram.edited[0][3])
    assert "iPhone" in employee_telegram.edited[0][2]
    assert "AirPods" not in employee_telegram.edited[0][2]
    assert _namespaces(employee_telegram.edited[0][3]) == {"emp"}


@pytest.mark.asyncio
async def test_employee_back_to_categories_reopens_category_list(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    db_session.add(
        PriceListDraft(items=_ITEMS, status="approved", approved_at=datetime.now(UTC))
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    await handle_employee_callback(
        db_session,
        {
            "id": "cb-back",
            "from": {"id": seed_employee.telegram_id},
            "message": {
                "message_id": 40,
                "chat": {"id": seed_employee.telegram_id},
            },
            "data": CallbackData(namespace="emp", action="collected_prices").encode(),
        },
        telegram=telegram,
    )
    text = telegram.edited[0][2]
    assert "Выберите категорию" in text
    assert _labels(telegram.edited[0][3]) == ["iPhone", "AirPods"]
