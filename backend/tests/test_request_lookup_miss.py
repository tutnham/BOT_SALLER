"""Режим «цены только из прайса»: create_request публикует цену или сообщает причину."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    PriceListDraft,
    RequestPriceState,
    TelegramOutbox,
)
from app.handlers.request_status_callbacks import handle_request_status_callback
from app.llm.client import set_llm_client
from app.parsers.canonical_sku import PRICE_LIST_SKU_KEY_FIELD
from app.services.first_price_publication_service import (
    replay_unresolved_price_list_requests,
)
from app.services.parser_diagnostics import price_lookup_miss_counts
from app.services.request_service import create_request
from tests.conftest import MockLLMClient, MockTelegramClient
from tests.test_channel_sku_price_projection import KEY_15
from tests.test_price_list_instant_answer import DRAFT_SKU, _approved_draft

EMPLOYEE_DM = 100100100
MB_SKU = "MacBook Neo A18|512GB|Indigo||"
MB_SOURCE = "MacBook Neo A18 512GB Indigo"


@pytest.mark.asyncio
async def test_rfq_off_without_price_list_notifies_miss(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 15 256GB Black",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.price_state == RequestPriceState.unresolved
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all() == []
    staff = [item for item in mock_telegram.sent if item[0] == seed_employee_telegram_id]
    assert len(staff) == 1
    _, text, reply_markup = staff[0]
    assert "Цена в прайсе не найдена" in text
    assert f"#{request.id}" in text
    assert f"reqstatus:lookup:{request.id}:0" in repr(reply_markup)


@pytest.mark.asyncio
async def test_rfq_off_sku_not_in_price_list_names_reason(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    await _approved_draft(db_session)
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 16 128GB Blue",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.unresolved
    staff = [item for item in mock_telegram.sent if item[0] == seed_employee_telegram_id]
    assert len(staff) == 1
    assert "нет в утверждённом прайсе" in staff[0][1]


@pytest.mark.asyncio
async def test_rfq_off_stale_price_list_notifies_age(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    await _approved_draft(db_session, approved_at=datetime.now(UTC) - timedelta(hours=30))
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 15 256GB Black",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.published
    staff = [item for item in mock_telegram.sent if item[0] == seed_employee_telegram_id]
    assert staff
    assert "ч назад" not in staff[0][1]


@pytest.mark.asyncio
async def test_rfq_off_publishes_match_without_suppliers(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    await _approved_draft(db_session)
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 15 256GB Black",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.price_state == RequestPriceState.published
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].kind == "client_price"
    assert "100500" in rows[0].text
    staff = [item for item in mock_telegram.sent if item[0] == seed_employee_telegram_id]
    assert len(staff) == 1
    assert f"#{request.id}" in staff[0][1]
    assert "отправлена клиенту" in staff[0][1]


@pytest.mark.asyncio
async def test_rfq_off_multi_position_reports_miss_only(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    await _approved_draft(db_session)
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 15 256GB Black\niPhone 16 128GB Blue",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    hit = next(item for item in outcome.requests if item.canonical_sku_key == KEY_15)
    miss = next(item for item in outcome.requests if item.canonical_sku_key != KEY_15)
    assert hit.price_state == RequestPriceState.published
    assert miss.price_state == RequestPriceState.unresolved
    assert outcome.sent_count == 0

    outbox = (
        await db_session.scalars(
            select(TelegramOutbox).where(
                TelegramOutbox.request_id.in_([hit.id, miss.id])
            )
        )
    ).all()
    assert [row.kind for row in outbox] == ["client_price"]

    staff = [item for item in mock_telegram.sent if item[0] == seed_employee_telegram_id]
    assert len(staff) == 1
    text = staff[0][1]
    assert f"#{miss.id}" in text
    assert "нет в утверждённом прайсе" in text


@pytest.mark.asyncio
async def test_miss_records_counter_and_operator_alert(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    set_llm_client(mock_llm)
    try:
        await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 16 128GB Blue",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    counts = await price_lookup_miss_counts(db_session)
    assert counts["no_approved_price_list"] == 1
    alerts_after_first = [
        (chat, text) for chat, text, _m in mock_telegram.sent if "[ALERT]" in text
    ]
    assert any("не найдена" in text for _chat, text in alerts_after_first)

    set_llm_client(mock_llm)
    try:
        await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 16 256GB Blue",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    counts = await price_lookup_miss_counts(db_session)
    assert counts["no_approved_price_list"] == 2
    alerts_after_second = [
        (chat, text) for chat, text, _m in mock_telegram.sent if "[ALERT]" in text
    ]
    assert len(alerts_after_second) == len(alerts_after_first)


@pytest.mark.asyncio
async def test_lookup_retry_miss_records_counter(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 16 128GB Blue",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)
    request = outcome.requests[0]
    assert await price_lookup_miss_counts(db_session) == {"no_approved_price_list": 1}

    await handle_request_status_callback(
        db_session,
        {
            "id": "cb-lookup-1",
            "from": {"id": seed_employee_telegram_id},
            "data": f"reqstatus:lookup:{request.id}:0",
            "message": {"chat": {"id": seed_employee_telegram_id, "type": "private"}},
        },
        telegram=mock_telegram,
    )

    counts = await price_lookup_miss_counts(db_session)
    assert counts["no_approved_price_list"] == 2
    from app.services.telemetry import get_metrics

    assert (
        get_metrics().price_lookup_miss.labels(code="no_approved_price_list")._value.get()
        >= 2
    )


@pytest.mark.asyncio
async def test_lookup_retry_after_hit_does_not_stamp_miss(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    await _approved_draft(db_session)
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 15 256GB Black",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)
    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.published
    before = await price_lookup_miss_counts(db_session)

    await handle_request_status_callback(
        db_session,
        {
            "id": "cb-lookup-hit",
            "from": {"id": seed_employee_telegram_id},
            "data": f"reqstatus:lookup:{request.id}:0",
            "message": {"chat": {"id": seed_employee_telegram_id, "type": "private"}},
        },
        telegram=mock_telegram,
    )

    assert await price_lookup_miss_counts(db_session) == before
    assert not any(
        "нет утверждённого прайса" in text
        for _chat, text, _m in mock_telegram.sent
    )


@pytest.mark.asyncio
async def test_instant_flag_off_does_not_publish_or_alert(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import get_settings

    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "false")
    get_settings.cache_clear()
    await _approved_draft(db_session)
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="iPhone 15 256GB Black",
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.unresolved
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all() == []
    assert await price_lookup_miss_counts(db_session) == {}
    assert not any("отправлена клиенту" in text for _c, text, _m in mock_telegram.sent)


@pytest.mark.asyncio
async def test_rfq_off_macbook_exact_key_publishes(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    draft = await _approved_draft(
        db_session,
        items=[
            {
                "sku_key": MB_SKU,
                "title": "MacBook Neo A18 512GB Indigo",
                "our_price": "180000.00",
                "currency": "RUB",
            }
        ],
    )
    draft.review_sources = [{"sku_key": MB_SKU, "purchase": "170000.00"}]
    await db_session.flush()
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text=MB_SOURCE,
            telegram=mock_telegram,
            price_list_sku_key=MB_SKU,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert outcome.sent_count == 0
    assert request.canonical_sku_key is None
    assert request.normalized_json.get(PRICE_LIST_SKU_KEY_FIELD) == MB_SKU
    assert request.price_state == RequestPriceState.published
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1
    assert "180000" in rows[0].text


@pytest.mark.asyncio
async def test_rfq_off_free_text_non_iphone_reports_neutral_reason(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text=MB_SOURCE,
            telegram=mock_telegram,
        )
    finally:
        set_llm_client(None)

    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.unresolved
    assert request.normalized_json.get(PRICE_LIST_SKU_KEY_FIELD) is None
    assert await price_lookup_miss_counts(db_session) == {"sku_unparsable": 1}
    staff = [item for item in mock_telegram.sent if item[0] == seed_employee_telegram_id]
    assert len(staff) == 1
    text = staff[0][1]
    assert "позиция не распознана" in text
    assert "«Новый запрос»" in text
    assert "товар не распознан как iPhone" not in text


@pytest.mark.asyncio
async def test_rfq_off_multi_position_drops_exact_key(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    draft = await _approved_draft(
        db_session,
        items=[
            {
                "sku_key": MB_SKU,
                "title": "MacBook Neo A18 512GB Indigo",
                "our_price": "180000.00",
                "currency": "RUB",
            },
            {
                "sku_key": DRAFT_SKU,
                "title": "iPhone 15 256GB Black",
                "our_price": "100500.00",
                "currency": "RUB",
            },
        ],
    )
    draft.review_sources = [
        {"sku_key": MB_SKU, "purchase": "170000.00"},
        {"sku_key": DRAFT_SKU, "purchase": "100000.00"},
    ]
    await db_session.flush()
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text=f"{MB_SOURCE}\niPhone 15 256GB Black",
            telegram=mock_telegram,
            price_list_sku_key=MB_SKU,
        )
    finally:
        set_llm_client(None)

    assert len(outcome.requests) == 2
    by_source = {row.source_text: row for row in outcome.requests}
    macbook = by_source[MB_SOURCE]
    iphone = by_source["iPhone 15 256GB Black"]
    assert macbook.normalized_json.get(PRICE_LIST_SKU_KEY_FIELD) is None
    assert iphone.normalized_json.get(PRICE_LIST_SKU_KEY_FIELD) is None
    assert macbook.price_state != RequestPriceState.published
    assert iphone.price_state == RequestPriceState.published
    outbox = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == iphone.id)
        )
    ).all()
    assert len(outbox) == 1
    assert "100500" in outbox[0].text


@pytest.mark.asyncio
async def test_replay_publishes_request_with_exact_key_only(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text=MB_SOURCE,
            telegram=mock_telegram,
            price_list_sku_key=MB_SKU,
        )
    finally:
        set_llm_client(None)
    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.unresolved

    db_session.add(
        PriceListDraft(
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
    )
    await db_session.flush()
    from app.services.approved_price_list_cache import invalidate_approved_price_list_cache

    invalidate_approved_price_list_cache()

    published = await replay_unresolved_price_list_requests(db_session, mock_telegram)

    assert published == 1
    await db_session.refresh(request)
    assert request.price_state == RequestPriceState.published
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1
    assert "180000" in rows[0].text


@pytest.mark.asyncio
async def test_lookup_retry_button_publishes_macbook_request(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    set_llm_client(mock_llm)
    try:
        outcome = await create_request(
            db_session,
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text=MB_SOURCE,
            telegram=mock_telegram,
            price_list_sku_key=MB_SKU,
        )
    finally:
        set_llm_client(None)
    request = outcome.requests[0]
    assert request.price_state == RequestPriceState.unresolved

    db_session.add(
        PriceListDraft(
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
    )
    await db_session.flush()

    await handle_request_status_callback(
        db_session,
        {
            "id": "cb-mb-lookup",
            "from": {"id": seed_employee_telegram_id},
            "data": f"reqstatus:lookup:{request.id}:0",
            "message": {"chat": {"id": seed_employee_telegram_id, "type": "private"}},
        },
        telegram=mock_telegram,
    )

    await db_session.refresh(request)
    assert request.price_state == RequestPriceState.published
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1
    assert "180000" in rows[0].text
