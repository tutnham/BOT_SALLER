"""Конструктор «Новый запрос» создаёт заявку и публикует цену прайса."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    PriceListDraft,
    PriceListItem,
    Request,
    RequestPriceState,
    TelegramOutbox,
)
from app.handlers.employee_home import handle_employee_callback
from app.llm.client import set_llm_client
from app.parsers.canonical_sku import PRICE_LIST_SKU_KEY_FIELD
from app.services.price_service import canonical_sku_key
from tests.conftest import MockLLMClient, MockTelegramClient

_SKU = canonical_sku_key(
    model="iPhone 17 Pro Max",
    storage="512GB",
    color="Orange",
    region="Japan",
    sim=None,
    strict=True,
)
MB_SKU = "MacBook Neo A18|512GB|Indigo||"


def _callback(data: str, *, chat_id: int, user_id: int, message_id: int) -> dict:
    return {
        "id": f"cb-{message_id}",
        "from": {"id": user_id},
        "message": {
            "message_id": message_id,
            "chat": {"id": chat_id, "type": "group"},
        },
        "data": data,
    }


@pytest.mark.asyncio
async def test_constructor_creates_request_and_queues_price(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    seed_group_chat_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    get_settings.cache_clear()
    db_session.add(
        PriceListDraft(
            items=[
                {
                    "sku_key": _SKU,
                    "title": "iPhone 17 Pro Max 512GB Orange Japan",
                    "our_price": "113700.00",
                    "currency": "RUB",
                }
            ],
            review_sources=[{"sku_key": _SKU, "purchase": "100000.00"}],
            status="approved",
            approved_at=datetime.now(UTC),
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    user_id = seed_employee.telegram_id
    chat_id = seed_group_chat_id

    await handle_employee_callback(
        db_session,
        _callback("emp:menu_new:0:0", chat_id=chat_id, user_id=user_id, message_id=1),
        telegram=telegram,
    )
    assert "iPhone" in _flat(telegram.edited[-1][3])
    assert telegram.edited[-1][1] == 1

    steps = [
        "emp:req_cat:1:0",
        "emp:req_step:iphone~17:0",
        "emp:req_step:iphone~17~Pro Max:0",
        "emp:req_step:iphone~17~Pro Max~512GB:0",
        "emp:req_step:iphone~17~Pro Max~512GB~Orange:0",
    ]
    for data in steps:
        await handle_employee_callback(
            db_session,
            _callback(data, chat_id=chat_id, user_id=user_id, message_id=1),
            telegram=telegram,
        )
    assert all(item[1] == 1 for item in telegram.edited)

    request = await db_session.scalar(select(Request))
    assert request is not None
    assert request.group_chat_id == seed_client_group.chat_id
    assert "iPhone 17 Pro Max" in (request.source_text or "")
    assert "512GB" in (request.source_text or "")
    assert "Orange" in (request.source_text or "")
    assert request.canonical_sku_key
    assert request.price_state == RequestPriceState.published
    outbox = await db_session.scalar(select(TelegramOutbox).where(TelegramOutbox.request_id == request.id))
    assert outbox is not None
    assert "113" in outbox.text


@pytest.mark.asyncio
async def test_group_catalog_edits_the_same_ephemeral_bubble() -> None:
    from app.telegram.staff_send import StaffOnlyGroupClient

    inner = MockTelegramClient()
    client = StaffOnlyGroupClient(inner, group_chat_id=-100, receiver_user_id=5)
    markup = {"inline_keyboard": [[{"text": "Apple Watch — 42 900 ₽", "callback_data": "x"}]]}
    await client.edit_message_text(
        -100,
        0,
        "Apple Watch",
        reply_markup=markup,
        ephemeral_message_id=42,
    )
    assert inner.sent == []
    assert inner.deleted == []
    assert inner.edited == [(-100, 42, "Apple Watch", markup)]


def _flat(markup: dict | None) -> list[str]:
    if not markup:
        return []
    return [button["text"] for row in markup["inline_keyboard"] for button in row]


@pytest.mark.asyncio
async def test_constructor_macbook_leaf_publishes_exact_price(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    seed_group_chat_id: int,
    monkeypatch: pytest.MonkeyPatch,
    mock_llm: MockLLMClient,
) -> None:
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    get_settings.cache_clear()
    draft = PriceListDraft(
        items=[
            {
                "sku_key": MB_SKU,
                "title": "MacBook Neo A18 512GB Indigo",
                "our_price": "180000.00",
                "currency": "RUB",
            }
        ],
        review_sources=[{"sku_key": MB_SKU, "purchase": "170000.00"}],
        status="approved",
        approved_at=datetime.now(UTC),
    )
    db_session.add(draft)
    await db_session.flush()
    db_session.add(
        PriceListItem(
            draft_id=draft.id,
            brand="Apple",
            family="macbook",
            generation="",
            variant="Neo",
            storage="512GB",
            color="Indigo",
            region="",
            sim="",
            title="MacBook Neo A18 512GB Indigo",
            price=Decimal("180000.00"),
            currency="RUB",
            sku_key=MB_SKU,
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    user_id = seed_employee.telegram_id
    chat_id = seed_group_chat_id

    await handle_employee_callback(
        db_session,
        _callback("emp:menu_new:0:0", chat_id=chat_id, user_id=user_id, message_id=1),
        telegram=telegram,
    )
    assert "MacBook" in _flat(telegram.edited[-1][3])

    set_llm_client(mock_llm)
    try:
        steps = [
            "emp:req_cat:5:0",
            "emp:req_step:macbook~Neo:0",
            "emp:req_step:macbook~Neo~512GB~Indigo:0",
        ]
        for index, data in enumerate(steps, start=2):
            await handle_employee_callback(
                db_session,
                _callback(data, chat_id=chat_id, user_id=user_id, message_id=index),
                telegram=telegram,
            )
    finally:
        set_llm_client(None)

    request = await db_session.scalar(select(Request))
    assert request is not None
    assert request.group_chat_id == seed_client_group.chat_id
    assert request.canonical_sku_key is None
    assert request.normalized_json.get(PRICE_LIST_SKU_KEY_FIELD) == MB_SKU
    assert request.price_state == RequestPriceState.published
    outbox = await db_session.scalar(
        select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
    )
    assert outbox is not None
    assert "180000" in outbox.text
