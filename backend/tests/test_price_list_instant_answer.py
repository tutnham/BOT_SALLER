"""Instant approved-price answers and employee-triggered cheaper channel prices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    ChannelSkuPrice,
    ClientGroup,
    MarkupRule,
    MessageKind,
    MessageOut,
    ParsedItem,
    PriceListDraft,
    RawPrice,
    Request,
    RequestPriceSelection,
    RequestPriceState,
    Supplier,
    SupplierRfqBatch,
    SupplierRfqBatchItem,
    TelegramOutbox,
)
from app.handlers.employee_commands import handle_employee_message
from app.llm.client import set_llm_client
from app.telegram.client import set_telegram_client
from app.telegram.webhook_router import _route_message
from app.parsers.canonical_sku import bridge_parsed_to_canonical
from app.parsers.nl_commands import parse_nl_command
from app.services.channel_sku_price_service import (
    publish_cheaper_channel_price,
    rebuild_channel_sku_prices,
)
from app.services.first_price_publication_service import (
    publish_parser_price,
    publish_price_list_price,
)
from app.services.markup_service import invalidate_markup_rules_cache
from app.services.price_service import (
    aggregate_today,
    canonical_sku_key,
    find_approved_price_list_price,
    lookup_approved_price_list,
)
from app.services.request_service import create_request
from tests.conftest import MockLLMClient, MockTelegramClient
from tests.test_channel_sku_price_projection import (
    KEY_15,
    _seed_channel_price,
)

DRAFT_SKU = canonical_sku_key(
    model="iPhone 15",
    storage="256GB",
    color="Black",
    region=None,
    sim=None,
    strict=True,
)


async def _approved_draft(
    session: AsyncSession,
    *,
    status: str = "approved",
    approved_at: datetime | None = None,
    items: list[dict] | None = None,
    with_sources: bool = True,
) -> PriceListDraft:
    approved_at = approved_at or datetime.now(UTC)
    draft_items = items if items is not None else [
        {"sku_key": DRAFT_SKU, "title": "iPhone 15", "our_price": "100500.00", "currency": "RUB"}
    ]
    review = [{"sku_key": DRAFT_SKU, "purchase": "100000.00"}] if with_sources else []
    draft = PriceListDraft(
        items=draft_items,
        review_sources=review,
        status=status,
        approved_at=approved_at,
    )
    session.add(draft)
    await session.flush()
    return draft


async def _request(session: AsyncSession, employee_id: int, group_chat_id: int) -> Request:
    request = Request(
        group_chat_id=group_chat_id,
        employee_id=employee_id,
        source_text="iPhone 15 256GB Black",
        canonical_sku_key=KEY_15,
        requested_qty=2,
        status="open",
    )
    session.add(request)
    await session.flush()
    return request


@pytest.fixture
def instant_answer_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()


def _enable_instant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def _isolate_approved_drafts(db_session: AsyncSession) -> None:
    await db_session.execute(delete(PriceListDraft))
    await db_session.flush()


@pytest.mark.asyncio
async def test_lookup_rejects_item_without_matching_purchase_source(
    db_session: AsyncSession,
) -> None:
    draft = await _approved_draft(db_session)
    draft.review_sources = [{"sku_key": "other|sku|key|here|*", "purchase": "1.00"}]
    await db_session.flush()
    assert await find_approved_price_list_price(db_session, canonical_sku_key=KEY_15) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["approved", "approved_partial", "approved_queued"])
async def test_lookup_bridges_strict_draft_key(
    db_session: AsyncSession, status: str
) -> None:
    draft = await _approved_draft(db_session, status=status)
    match = await find_approved_price_list_price(db_session, canonical_sku_key=KEY_15)
    assert match is not None
    assert match.draft_id == draft.id
    assert match.client_price == Decimal("100500.00")
    assert match.purchase_price == Decimal("100000.00")
    assert bridge_parsed_to_canonical(model="Samsung S24", storage="256GB") is None


@pytest.mark.asyncio
async def test_create_request_publishes_price_and_skips_suppliers(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    instant_answer_on: None,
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
    assert request.requested_qty == 1
    assert (
        await db_session.scalars(
            select(MessageOut).where(
                MessageOut.kind == MessageKind.ask,
                MessageOut.request_id == request.id,
            )
        )
    ).all() == []
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].text == "По вашему запросу\nЦена: 100500 ₽"
    assert rows[0].dedupe_key == f"request:{request.id}:price-list"
    selection = await db_session.scalar(
        select(RequestPriceSelection).where(RequestPriceSelection.request_id == request.id)
    )
    assert selection is not None
    assert selection.selected_quote_id is None
    assert selection.purchase_unit_price == Decimal("100000.00")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "with_sources"),
    [("pending", True), ("rejected", True), ("approved", False)],
)
async def test_missing_usable_price_falls_back_to_supplier_request(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    with_sources: bool,
) -> None:
    _enable_instant(monkeypatch)
    await _approved_draft(db_session, status=status, with_sources=with_sources)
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
    assert outcome.sent_count >= 1
    request = outcome.requests[0]
    assert request.price_state != RequestPriceState.published
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all() == []


@pytest.mark.asyncio
async def test_publication_failure_rolls_back_and_keeps_supplier_fallback(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    instant_answer_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_audit(*args, **kwargs) -> None:
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr("app.services.audit_service.record_audit", fail_audit)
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
    assert outcome.sent_count >= 1
    request = outcome.requests[0]
    assert request.price_state != RequestPriceState.published
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all() == []
    assert (
        await db_session.scalars(
            select(RequestPriceSelection).where(
                RequestPriceSelection.request_id == request.id
            )
        )
    ).all() == []


@pytest.mark.asyncio
async def test_latest_approval_wins_and_publication_is_idempotent(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    instant_answer_on: None,
) -> None:
    await _approved_draft(db_session, approved_at=datetime.now(UTC))
    await _approved_draft(
        db_session,
        approved_at=datetime.now(UTC) + timedelta(hours=1),
        items=[{"sku_key": DRAFT_SKU, "title": "iPhone 15", "our_price": "99900.00", "currency": "RUB"}],
    )
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    assert await publish_price_list_price(db_session, request=request) is True
    assert await publish_price_list_price(db_session, request=request) is False
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1
    assert "99900" in rows[0].text


async def _closed_group(db_session: AsyncSession, chat_id: int) -> ClientGroup:
    group = ClientGroup(chat_id=chat_id, title="Клиент", active=True)
    db_session.add(group)
    await db_session.flush()
    group.closed_at = datetime.now(UTC)
    await db_session.flush()
    return group


@pytest.mark.asyncio
async def test_publishing_price_leaves_closed_chat_when_miniapp_is_off(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    instant_answer_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Флаг выключен: цена клиенту уходит, архив беседы боевой путь не открывает."""
    monkeypatch.setattr(get_settings(), "miniapp_enabled", False)
    await _approved_draft(db_session, approved_at=datetime.now(UTC))
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    group = await _closed_group(db_session, seed_group_chat_id)
    closed_at = group.closed_at

    assert await publish_price_list_price(db_session, request=request) is True

    await db_session.refresh(group)
    assert group.closed_at == closed_at
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_publishing_price_reopens_a_closed_conversation_when_miniapp_is_on(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    instant_answer_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """При включённом мини-аппе цена клиенту возвращает беседу в активные."""
    monkeypatch.setattr(get_settings(), "miniapp_enabled", True)
    await _approved_draft(db_session, approved_at=datetime.now(UTC))
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    group = await _closed_group(db_session, seed_group_chat_id)

    assert await publish_price_list_price(db_session, request=request) is True

    await db_session.refresh(group)
    assert group.closed_at is None


@pytest.mark.asyncio
async def test_reopen_failure_keeps_the_queued_client_price(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    instant_answer_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Сбой записи архива не откатывает цену, которая уже стоит в outbox."""
    monkeypatch.setattr(get_settings(), "miniapp_enabled", True)
    await _approved_draft(db_session, approved_at=datetime.now(UTC))
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    group = await _closed_group(db_session, seed_group_chat_id)
    closed_at = group.closed_at
    real_execute = db_session.execute

    async def execute(statement, *args, **kwargs):
        if statement.__class__.__name__ == "Update" and "client_groups" in str(
            getattr(statement, "table", "")
        ):
            raise RuntimeError("closed_at write failed")
        return await real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db_session, "execute", execute)

    assert await publish_price_list_price(db_session, request=request) is True

    await db_session.refresh(group)
    assert group.closed_at == closed_at
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(rows) == 1


async def _seed_channel(
    db_session: AsyncSession,
    mock_llm: MockLLMClient,
    supplier: Supplier,
    purchase: int,
) -> None:
    now = datetime.now(UTC)
    await _seed_channel_price(
        db_session, mock_llm, supplier, purchase, post_date=now
    )
    await rebuild_channel_sku_prices(db_session, await aggregate_today(db_session), now=now)


@pytest.mark.asyncio
async def test_cheaper_channel_reprice_and_staff_only_below_purchase(
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_group_chat_id: int,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    channel_price_flags_on: None,
    instant_answer_on: None,
) -> None:
    await _approved_draft(
        db_session,
        items=[{"sku_key": DRAFT_SKU, "title": "iPhone 15", "our_price": "102000.00", "currency": "RUB"}],
    )
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    assert await publish_price_list_price(db_session, request=request)
    set_llm_client(mock_llm)
    try:
        await _seed_channel(db_session, mock_llm, seed_channel_supplier, 100200)
        now = datetime.now(UTC)
        fresh = await db_session.scalar(
            select(ChannelSkuPrice).where(
                ChannelSkuPrice.canonical_sku_key == KEY_15,
                ChannelSkuPrice.invalidated_at.is_(None),
                ChannelSkuPrice.expires_at > now,
            )
        )
        assert fresh is not None
        assert fresh.client_unit_price == Decimal("100700.00"), fresh.client_unit_price
        published = await db_session.scalar(
            select(RequestPriceSelection).where(
                RequestPriceSelection.request_id == request.id,
                RequestPriceSelection.status == "published",
            )
        )
        from app.services.channel_sku_price_service import get_fresh_channel_price
        fresh_lookup = await get_fresh_channel_price(db_session, canonical_sku_key=KEY_15, now=now)
        assert fresh_lookup is not None and fresh_lookup.client_unit_price == Decimal("100700.00"), fresh_lookup
        assert published is not None and published.client_unit_price == Decimal("102000.00"), published
        assert fresh_lookup.client_unit_price < published.client_unit_price
        assert await publish_cheaper_channel_price(
            db_session, telegram=mock_telegram, request_id=request.id, now=now
        ) == "published"
        rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
        assert len(rows) == 2
        assert "100700" in rows[-1].text
        assert await publish_cheaper_channel_price(
            db_session, telegram=mock_telegram, request_id=request.id, now=now
        ) == "no_better"

        # A lower purchase price stays staff-only and cannot replace the client price.
        fresh = await db_session.scalar(
            select(ChannelSkuPrice).where(
                ChannelSkuPrice.canonical_sku_key == KEY_15,
                ChannelSkuPrice.invalidated_at.is_(None),
                ChannelSkuPrice.expires_at > now,
            )
        )
        assert fresh is not None
        fresh.purchase_unit_price = Decimal("99000")
        fresh.client_unit_price = Decimal("99500")
        await db_session.flush()
        assert await publish_cheaper_channel_price(
            db_session, telegram=mock_telegram, request_id=request.id, now=now
        ) == "below_purchase"
        assert len(
            (
                await db_session.scalars(
                    select(TelegramOutbox).where(
                        TelegramOutbox.request_id == request.id
                    )
                )
            ).all()
        ) == 2
        assert mock_telegram.ephemeral_message_parameters[-1] is not None
    finally:
        set_llm_client(None)


@pytest.mark.asyncio
async def test_batch_skips_rfq_only_for_price_list_match(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    instant_answer_on: None,
) -> None:
    from app.services.batch_request_service import confirm_batch, create_draft_batch

    await _approved_draft(db_session)
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black\niPhone 14 128GB Yellow",
    )
    await confirm_batch(
        db_session, batch=batch, expected_version=batch.version, telegram=mock_telegram
    )
    rfq_requests = set(
        (await db_session.scalars(
            select(SupplierRfqBatchItem.request_id).where(
                SupplierRfqBatchItem.request_id.in_([item.id for item in batch.requests])
            )
        )).all()
    )
    matched = next(item for item in batch.requests if item.canonical_sku_key == KEY_15)
    unmatched = next(item for item in batch.requests if item.canonical_sku_key != KEY_15)
    assert matched.price_state == RequestPriceState.published
    assert matched.id not in rfq_requests
    assert unmatched.id in rfq_requests


@pytest.mark.asyncio
async def test_batch_reconfirm_does_not_repeat_instant_publication_or_rfq(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    instant_answer_on: None,
) -> None:
    from app.services.batch_request_service import (
        BatchNotEditableError,
        confirm_batch,
        create_draft_batch,
    )

    await _approved_draft(db_session)
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
    )
    await confirm_batch(
        db_session, batch=batch, expected_version=batch.version, telegram=mock_telegram
    )
    request_ids = [item.id for item in batch.requests]
    outbox_before = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id.in_(request_ids))
        )
    ).all()
    rfq_batches_before = (
        await db_session.scalars(
            select(SupplierRfqBatch).where(SupplierRfqBatch.batch_id == batch.id)
        )
    ).all()
    with pytest.raises(BatchNotEditableError):
        await confirm_batch(
            db_session, batch=batch, expected_version=batch.version, telegram=mock_telegram
        )
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id.in_(request_ids))
        )
    ).all() == outbox_before
    assert (
        await db_session.scalars(
            select(SupplierRfqBatch).where(SupplierRfqBatch.batch_id == batch.id)
        )
    ).all() == rfq_batches_before


@pytest.mark.asyncio
async def test_ask_in_client_chat_replies_in_that_chat(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    seed_client_group,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    rfq_off: None,
) -> None:
    await _approved_draft(db_session)
    set_llm_client(mock_llm)
    set_telegram_client(mock_telegram)
    try:
        message = {
            "message_id": 77,
            "from": {"id": seed_employee_telegram_id},
            "chat": {"id": seed_group_chat_id, "type": "supergroup"},
            "text": "/ask iPhone 15 256GB Black",
        }
        assert await _route_message(db_session, message) == "ok"
    finally:
        set_llm_client(None)
        set_telegram_client(None)
    group = [
        (text, ephemeral)
        for (chat_id, text, _markup), ephemeral in zip(
            mock_telegram.sent, mock_telegram.ephemeral_message_parameters, strict=True
        )
        if chat_id == seed_group_chat_id
    ]
    assert [text for text, _ephemeral in group] == ["Запрос принят"]
    assert group[0][1] == {"receiver_user_id": seed_employee_telegram_id}
    assert (seed_group_chat_id, 77) in mock_telegram.deleted
    assert seed_client_group.chat_id == seed_group_chat_id
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.chat_id == seed_group_chat_id)
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].text == "По вашему запросу\nЦена: 100500 ₽"


@pytest.mark.asyncio
async def test_cheaper_command_sends_ack_to_employee_dm(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
    mock_telegram: MockTelegramClient,
    channel_price_flags_on: None,
) -> None:
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    mock_telegram.sent.clear()
    message = {
        "from": {"id": seed_employee_telegram_id},
        "chat": {"id": seed_group_chat_id, "type": "supergroup"},
        "text": f"/cheaper {request.id}",
    }
    assert await handle_employee_message(
        db_session, message, telegram=mock_telegram
    ) == "ok"
    assert len(mock_telegram.sent) == 1
    assert mock_telegram.sent[0][0] == seed_employee_telegram_id


@pytest.mark.asyncio
async def test_cheaper_command_rejects_request_from_another_group(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    channel_price_flags_on: None,
) -> None:
    request = await _request(db_session, seed_employee.id, -1009999999999)
    message = {
        "from": {"id": seed_employee_telegram_id},
        "chat": {"id": seed_group_chat_id, "type": "supergroup"},
        "text": f"/cheaper {request.id}",
    }
    telegram = MockTelegramClient()
    assert await handle_employee_message(db_session, message, telegram=telegram) == "ok"
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all() == []
    assert len(telegram.sent) == 1
    assert telegram.sent[0][0] == seed_employee_telegram_id
    assert "не найдена" in telegram.sent[0][1]


@pytest.mark.asyncio
async def test_cheaper_nl_ack_goes_to_employee_dm(
    db_session: AsyncSession,
    seed_employee,
    seed_employee_telegram_id: int,
    seed_group_chat_id: int,
    channel_price_flags_on: None,
) -> None:
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    telegram = MockTelegramClient()
    message = {
        "from": {"id": seed_employee_telegram_id},
        "chat": {"id": seed_group_chat_id, "type": "supergroup"},
        "text": f"дешевле #{request.id}",
    }
    assert await handle_employee_message(db_session, message, telegram=telegram) == "ok"
    assert len(telegram.sent) == 1
    assert telegram.sent[0][0] == seed_employee_telegram_id


def test_cheaper_nl_does_not_steal_bargain_synonym() -> None:
    assert parse_nl_command("дешевле #12").intent == "cheaper"
    assert parse_nl_command("найди дешевле #12").intent == "cheaper"
    bargain = parse_nl_command("можно дешевле 90000 #12")
    assert bargain is not None
    assert bargain.intent == "bargain"


@pytest.mark.asyncio
async def test_lookup_returns_supplier_id_from_review_sources(
    db_session: AsyncSession,
) -> None:
    draft = await _approved_draft(db_session)
    draft.review_sources = [
        {"sku_key": DRAFT_SKU, "purchase": "100000.00", "supplier_id": 777}
    ]
    await db_session.flush()

    lookup = await lookup_approved_price_list(db_session, canonical_sku_key=KEY_15)

    assert lookup.match is not None
    assert lookup.reason is None
    assert lookup.match.supplier_id == 777
    assert lookup.match.purchase_price == Decimal("100000.00")
    assert lookup.draft_id == draft.id


@pytest.mark.asyncio
async def test_lookup_without_color_finds_colored_price(db_session: AsyncSession) -> None:
    await _approved_draft(db_session)
    plain = "v1|apple|iphone|15|256|*|*|*"

    lookup = await lookup_approved_price_list(db_session, canonical_sku_key=plain)

    assert lookup.match is not None
    assert lookup.match.client_price == Decimal("100500.00")


@pytest.mark.asyncio
async def test_lookup_without_supplier_id_still_matches(db_session: AsyncSession) -> None:
    await _approved_draft(db_session)

    lookup = await lookup_approved_price_list(db_session, canonical_sku_key=KEY_15)

    assert lookup.match is not None
    assert lookup.match.supplier_id is None


@pytest.mark.asyncio
async def test_lookup_miss_reasons(db_session: AsyncSession) -> None:
    assert (
        await lookup_approved_price_list(db_session, canonical_sku_key=KEY_15)
    ).reason is not None
    assert (
        await lookup_approved_price_list(db_session, canonical_sku_key=KEY_15)
    ).reason.code == "no_approved_price_list"

    empty = await lookup_approved_price_list(db_session, canonical_sku_key="")
    assert empty.reason is not None
    assert empty.reason.code == "sku_unparsable"

    draft = await _approved_draft(db_session)
    draft.review_sources = [{"sku_key": "other|sku|key|here|*", "purchase": "1.00"}]
    await db_session.flush()
    no_purchase = await lookup_approved_price_list(
        db_session, canonical_sku_key=KEY_15
    )
    assert no_purchase.reason is not None
    assert no_purchase.reason.code == "sku_no_purchase_source"
    assert no_purchase.draft_id == draft.id

    draft.items = [
        {"sku_key": "other|sku|key|here|*", "title": "Другое", "our_price": "5.00", "currency": "RUB"}
    ]
    await db_session.flush()
    not_in_list = await lookup_approved_price_list(
        db_session, canonical_sku_key=KEY_15
    )
    assert not_in_list.reason is not None
    assert not_in_list.reason.code == "sku_not_in_price_list"


@pytest.mark.asyncio
async def test_lookup_reports_stale_draft(db_session: AsyncSession) -> None:
    await _approved_draft(
        db_session, approved_at=datetime.now(UTC) - timedelta(hours=30)
    )

    lookup = await lookup_approved_price_list(db_session, canonical_sku_key=KEY_15)

    assert lookup.match is None
    assert lookup.reason is not None
    assert lookup.reason.code == "price_list_stale"
    assert lookup.draft_age_hours is not None
    assert lookup.draft_age_hours > 26


@pytest.mark.asyncio
async def test_parser_button_sends_marked_up_price_to_client_chat(
    db_session: AsyncSession,
    seed_employee,
    seed_group_chat_id: int,
    seed_suppliers: list[Supplier],
) -> None:
    cheap, dear = seed_suppliers[0], seed_suppliers[1]
    db_session.add(
        MarkupRule(
            category="iphone",
            rule_key="test_parser_button_iphone",
            model_pattern=r"iphone 15",
            markup_fixed=Decimal("500"),
            priority=1,
            active=True,
        )
    )
    for supplier, price, digest in (
        (cheap, "100000.00", "test-parser-button-cheap"),
        (dear, "110000.00", "test-parser-button-dear"),
    ):
        raw = RawPrice(
            supplier_id=supplier.id,
            text=f"iPhone 15 256 Black {price}",
            content_hash=digest,
            source="channel_post",
            received_at=datetime.now(UTC),
        )
        db_session.add(raw)
        await db_session.flush()
        db_session.add(
            ParsedItem(
                raw_price_id=raw.id,
                sku_key=DRAFT_SKU,
                model="iPhone 15",
                storage="256GB",
                color="Black",
                price=Decimal(price),
                currency="RUB",
            )
        )
    request = await _request(db_session, seed_employee.id, seed_group_chat_id)
    invalidate_markup_rules_cache()

    status, note = await publish_parser_price(db_session, request=request)
    assert status == "sent"
    assert "100 000 ₽" in note
    assert cheap.name in note
    assert dear.name not in note
    assert request.price_state == RequestPriceState.published
    outbox = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.request_id == request.id)
        )
    ).all()
    assert len(outbox) == 1
    assert outbox[0].chat_id == seed_group_chat_id
    assert outbox[0].text == "По вашему запросу\nЦена: 110500 ₽"
    again, again_note = await publish_parser_price(db_session, request=request)
    assert again == "already"
    assert again_note == ""


MB_SKU = "MacBook Neo A18|512GB|Indigo||"
_MB_ITEM = {
    "sku_key": MB_SKU,
    "title": "MacBook Neo A18 512GB Indigo",
    "our_price": "180000.00",
    "currency": "RUB",
}


@pytest.mark.asyncio
async def test_lookup_exact_key_finds_non_iphone_row(db_session: AsyncSession) -> None:
    draft = await _approved_draft(db_session, items=[_MB_ITEM])
    draft.review_sources = [{"sku_key": MB_SKU, "purchase": "170000.00"}]
    await db_session.flush()

    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key="", price_list_sku_key=MB_SKU
    )

    assert lookup.reason is None
    assert lookup.match is not None
    assert lookup.match.sku_key == MB_SKU
    assert lookup.match.client_price == Decimal("180000.00")
    assert lookup.match.purchase_price == Decimal("170000.00")
    assert lookup.draft_id == draft.id


@pytest.mark.asyncio
async def test_lookup_exact_key_absent_from_draft(db_session: AsyncSession) -> None:
    await _approved_draft(db_session)

    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key="", price_list_sku_key=MB_SKU
    )

    assert lookup.match is None
    assert lookup.reason is not None
    assert lookup.reason.code == "sku_not_in_price_list"


@pytest.mark.asyncio
async def test_lookup_exact_key_without_purchase_source(db_session: AsyncSession) -> None:
    draft = await _approved_draft(db_session, items=[_MB_ITEM])
    draft.review_sources = [{"sku_key": "other|sku|key|here|*", "purchase": "1.00"}]
    await db_session.flush()

    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key="", price_list_sku_key=MB_SKU
    )

    assert lookup.match is None
    assert lookup.reason is not None
    assert lookup.reason.code == "sku_no_purchase_source"
    assert lookup.draft_id == draft.id


@pytest.mark.asyncio
async def test_lookup_exact_key_finds_iphone_row(db_session: AsyncSession) -> None:
    """Точный ключ строки прайса находит iPhone без канонического моста."""
    await _approved_draft(db_session)

    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key="", price_list_sku_key=DRAFT_SKU
    )

    assert lookup.reason is None
    assert lookup.match is not None
    assert lookup.match.sku_key == DRAFT_SKU
    assert lookup.match.client_price == Decimal("100500.00")


@pytest.mark.asyncio
async def test_lookup_exact_key_wins_over_canonical_match(db_session: AsyncSession) -> None:
    """Точный ключ берёт только выбранную строку: canonical-совпадение не фолбэк."""
    await _approved_draft(db_session)

    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key=KEY_15, price_list_sku_key=MB_SKU
    )

    assert lookup.match is None
    assert lookup.reason is not None
    assert lookup.reason.code == "sku_not_in_price_list"


@pytest.mark.asyncio
async def test_lookup_exact_key_matches_chosen_row_among_several(
    db_session: AsyncSession,
) -> None:
    draft = await _approved_draft(
        db_session,
        items=[
            _MB_ITEM,
            {
                "sku_key": "MacBook Neo A18|256GB|Indigo||",
                "title": "MacBook Neo A18 256GB Indigo",
                "our_price": "150000.00",
                "currency": "RUB",
            },
        ],
    )
    draft.review_sources = [
        {"sku_key": MB_SKU, "purchase": "170000.00"},
        {"sku_key": "MacBook Neo A18|256GB|Indigo||", "purchase": "140000.00"},
    ]
    await db_session.flush()

    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key="", price_list_sku_key=MB_SKU
    )

    assert lookup.reason is None
    assert lookup.match is not None
    assert lookup.match.sku_key == MB_SKU
    assert lookup.match.client_price == Decimal("180000.00")
