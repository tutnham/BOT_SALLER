"""Publish the first valid same-day price to the client exactly once.

Uniqueness is guaranteed by the database, not by in-process locks:
``request_price_selections.idempotency_key`` (partial unique) and
``telegram_outbox.dedupe_key`` (unique). The client message is only enqueued
here; delivery happens in the existing outbox worker.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from loguru import logger
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from typing import TYPE_CHECKING

from app.config import get_settings

if TYPE_CHECKING:
    from app.services.price_service import ApprovedPriceListSnapshot
from app.db.models import (
    ClientGroup,
    PriceSelectionStatus,
    Quote,
    Request,
    RequestPriceSelection,
    RequestPriceState,
    RequestStatus,
    TelegramOutbox,
    TelegramOutboxStatus,
)
from app.parsers.canonical_sku import (
    PRICE_LIST_SKU_KEY_FIELD,
    price_list_sku_key_from_normalized,
)
from app.services.best_quote_service import select_best_quote_for_request
from app.telegram.client import TelegramClientProtocol
from app.templates.messages_ru import render_template
from app.utils.business_time import get_business_day_bounds

FIRST_PRICE_KEY = "request:{request_id}:first-client-price"
REASON_FIRST_QUOTE = "first_valid_today"
REASON_KNOWN_TODAY = "known_today"
REASON_PRICE_LIST = "approved_price_list"
REASON_PARSER = "parser_price"
PRICE_LIST_KEY = "request:{request_id}:price-list"


def first_client_price_key(request_id: int) -> str:
    return FIRST_PRICE_KEY.format(request_id=request_id)


async def publish_first_valid_price(
    session: AsyncSession,
    *,
    request_id: int,
    trigger: str,
    now: datetime | None = None,
) -> bool:
    """Publish the first eligible same-day reply. Returns True when newly published.

    ``trigger`` is ``first_quote`` or ``known_today``. A closed request, a missing
    route, or an already published price all result in a silent no-op.
    """
    settings = get_settings()
    if not settings.auto_publish_first_valid_price:
        return False

    moment = now or datetime.now(UTC)
    request = await session.get(Request, request_id)
    if request is None or request.status in (RequestStatus.closed, RequestStatus.cancelled):
        return False
    if request.price_state == RequestPriceState.published:
        return False

    from app.services.channel_sku_price_service import channel_price_is_client_source

    if await channel_price_is_client_source(session, request.id):
        return False

    result = await select_best_quote_for_request(
        session, request_id, now=moment, mode="first_eligible"
    )
    if result.selected_quote_id is None or result.client_unit_price is None:
        logger.info(
            "client price skipped request_id={} reason={} rejected={}",
            request_id,
            result.selection_reason,
            result.rejected_candidate_reasons,
        )
        return False

    quote = await session.get(Quote, result.selected_quote_id)
    if quote is None or not _observed_today(quote, moment, settings.tz):
        return False

    key = first_client_price_key(request_id)
    text = render_template(
        "supplier_quote_parsed", request_id=request_id, price=result.client_unit_price
    )
    inserted_id = await _insert_published_selection(
        session,
        request=request,
        result_quote_id=quote.id,
        result_supplier_id=result.selected_supplier_id,
        purchase=result.purchase_unit_price,
        qty=result.requested_qty,
        client_price=result.client_unit_price,
        candidate_count=result.candidate_count,
        rejected=result.rejected_candidate_reasons,
        key=key,
        reason=REASON_KNOWN_TODAY if trigger == "known_today" else REASON_FIRST_QUOTE,
        moment=moment,
        selection_reason=result.selection_reason,
    )
    if inserted_id is None:
        logger.info("client price already published request_id={}", request_id)
        from app.services.telemetry import record_duplicate_publication_prevented

        record_duplicate_publication_prevented()
        return False

    outbox_id = await enqueue_client_message(
        session, dedupe_key=key, chat_id=request.group_chat_id, text=text, request_id=request_id
    )
    selection = await session.get(RequestPriceSelection, inserted_id)
    if selection is not None:
        selection.telegram_outbox_id = outbox_id
    request.price_state = RequestPriceState.published
    await session.flush()
    from app.services.telemetry import record_client_price_publication

    record_client_price_publication(
        REASON_KNOWN_TODAY if trigger == "known_today" else REASON_FIRST_QUOTE
    )
    return True


async def publish_price_list_price(
    session: AsyncSession,
    *,
    request: Request,
    now: datetime | None = None,
    price_snapshot: "ApprovedPriceListSnapshot | None" = None,
) -> bool:
    """Publish the approved list price once, without contacting suppliers."""
    settings = get_settings()
    # Флаг гасит мгновенный ответ и при выключенном RFQ.
    lookup_enabled = settings.price_list_instant_answer_enabled
    exact_sku_key = price_list_sku_key_from_normalized(request.normalized_json)
    if not lookup_enabled or (not request.canonical_sku_key and not exact_sku_key):
        return False
    if request.status in (RequestStatus.closed, RequestStatus.cancelled):
        return False
    if request.price_state == RequestPriceState.published:
        return False

    from app.services.price_service import find_approved_price_list_price

    match = await find_approved_price_list_price(
        session,
        canonical_sku_key=request.canonical_sku_key or "",
        price_list_sku_key=exact_sku_key,
        snapshot=price_snapshot,
    )
    if match is None:
        return False

    moment = now or datetime.now(UTC)
    key = PRICE_LIST_KEY.format(request_id=request.id)
    await lock_price_selection(session, request.id)
    inserted_id = await _insert_published_selection(
        session,
        request=request,
        result_quote_id=None,
        result_supplier_id=match.supplier_id,
        purchase=match.purchase_price,
        qty=request.requested_qty,
        client_price=match.client_price,
        candidate_count=1,
        rejected={},
        key=key,
        reason=REASON_PRICE_LIST,
        moment=moment,
        selection_reason=REASON_PRICE_LIST,
    )
    if inserted_id is None:
        from app.services.telemetry import record_duplicate_publication_prevented

        record_duplicate_publication_prevented()
        return False

    outbox_id = await enqueue_client_message(
        session,
        dedupe_key=key,
        chat_id=int(request.group_chat_id),
        text=render_template(
            "supplier_quote_parsed", request_id=request.id, price=match.client_price
        ),
        request_id=request.id,
    )
    selection = await session.get(RequestPriceSelection, inserted_id)
    if selection is not None:
        selection.telegram_outbox_id = outbox_id
    request.price_state = RequestPriceState.published
    await session.flush()

    from app.services.audit_service import record_audit
    from app.services.telemetry import record_client_price_publication

    record_client_price_publication(REASON_PRICE_LIST)
    await record_audit(
        session,
        action="price_list_instant_answer",
        entity_type="request",
        entity_id=str(request.id),
        new_state={
            "draft_id": match.draft_id,
            "client_price": str(match.client_price),
            "sku_key": match.sku_key,
        },
    )
    return True


async def publish_price_list_price_safe(
    session: AsyncSession,
    request: Request,
    *,
    price_snapshot: "ApprovedPriceListSnapshot | None" = None,
) -> bool:
    """Price lookup must not break the existing supplier request fallback."""
    request_id = request.id
    try:
        async with session.begin_nested():
            return await publish_price_list_price(
                session, request=request, price_snapshot=price_snapshot
            )
    except Exception:
        logger.exception("price_list_instant_answer_failed request_id={}", request_id)
        await session.refresh(request)
        return False


def _parser_staff_note(found: object) -> str:
    from app.services.price_service import format_rub_amount

    cheaper = getattr(found, "cheaper", ())
    if not cheaper:
        return ""
    lines = [
        render_template(
            "parser_price_cheaper",
            price_text=format_rub_amount(item.purchase_price),
            supplier=item.supplier_name or "поставщик",
        )
        for item in found.cheaper
    ]
    return "\n".join(lines)


async def publish_parser_price(
    session: AsyncSession,
    *,
    request: Request,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Отправить клиенту самую дорогую сегодняшнюю цену парсера с наценкой.

    Второй элемент — текст для чата с ботом о более дешёвых закупах. В чат
    заказчика он не попадает.
    """
    if request.status in (RequestStatus.closed, RequestStatus.cancelled):
        return "closed", ""
    if not request.canonical_sku_key:
        return "missing", ""
    if request.price_state == RequestPriceState.published:
        return "already", ""

    from app.services.price_service import find_today_parser_price

    found = await find_today_parser_price(
        session, canonical_sku_key=request.canonical_sku_key
    )
    if found is None:
        return "missing", ""
    match = found.chosen
    note = _parser_staff_note(found)

    moment = now or datetime.now(UTC)
    key = PRICE_LIST_KEY.format(request_id=request.id)
    await lock_price_selection(session, request.id)
    inserted_id = await _insert_published_selection(
        session,
        request=request,
        result_quote_id=None,
        result_supplier_id=match.supplier_id,
        purchase=match.purchase_price,
        qty=request.requested_qty,
        client_price=match.client_price,
        candidate_count=1 + len(found.cheaper),
        rejected={},
        key=key,
        reason=REASON_PARSER,
        moment=moment,
        selection_reason=REASON_PARSER,
    )
    if inserted_id is None:
        return "already", ""

    outbox_id = await enqueue_client_message(
        session,
        dedupe_key=key,
        chat_id=int(request.group_chat_id),
        text=render_template(
            "supplier_quote_parsed", request_id=request.id, price=match.client_price
        ),
        request_id=request.id,
    )
    selection = await session.get(RequestPriceSelection, inserted_id)
    if selection is not None:
        selection.telegram_outbox_id = outbox_id
    request.price_state = RequestPriceState.published
    await session.flush()
    return "sent", note


async def publish_parser_price_safe(session: AsyncSession, request: Request) -> tuple[str, str]:
    request_id = request.id
    try:
        async with session.begin_nested():
            return await publish_parser_price(session, request=request)
    except Exception:
        logger.exception("parser_price_failed request_id={}", request_id)
        await session.refresh(request)
        return "missing", ""


async def replay_unresolved_price_list_requests(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
) -> int:
    """После утверждения прайса опубликовать цену открытым заявкам, которым её не было.

    Повторный промах не алертится: причина уже ушла в момент создания заявки.
    Уже опубликованная заявка сюда не попадает, ключ outbox всё равно один.
    """
    from app.services.alert_service import notify_request_staff
    from app.services.price_service import load_approved_price_list_snapshot

    max_id = int(await session.scalar(select(func.max(Request.id))) or 0)
    if max_id == 0:
        return 0
    snapshot = await load_approved_price_list_snapshot(session)
    published = 0
    last_id = 0
    page_size = 100
    status_open = Request.status.notin_((RequestStatus.closed, RequestStatus.cancelled))
    has_sku = or_(
        and_(Request.canonical_sku_key.is_not(None), Request.canonical_sku_key != ""),
        Request.normalized_json[PRICE_LIST_SKU_KEY_FIELD].astext != "",
    )
    not_published = or_(
        Request.price_state.is_(None),
        Request.price_state != RequestPriceState.published.value,
    )
    while last_id < max_id:
        rows = (
            await session.scalars(
                select(Request)
                .where(
                    Request.id > last_id,
                    Request.id <= max_id,
                    status_open,
                    has_sku,
                    not_published,
                )
                .order_by(Request.id.asc())
                .limit(page_size)
            )
        ).all()
        if not rows:
            break
        for request in rows:
            last_id = int(request.id)
            if not await publish_price_list_price_safe(
                session, request, price_snapshot=snapshot
            ):
                continue
            published += 1
            await notify_request_staff(
                session,
                employee_id=request.employee_id,
                client_group_id=int(request.group_chat_id),
                text=render_template("price_lookup_done", request_id=request.id),
                telegram=telegram,
            )
    return published


async def enqueue_client_message(
    session: AsyncSession,
    *,
    dedupe_key: str,
    chat_id: int,
    text: str,
    request_id: int,
    reply_markup: dict[str, object] | None = None,
) -> int | None:
    """Queue a client message directly.

    ``messages_out`` requires a supplier, and a client price has none, so the
    row goes straight into ``telegram_outbox``. The unique ``dedupe_key`` is the
    second line of duplicate protection.
    """
    inserted = (
        await session.execute(
            pg_insert(TelegramOutbox)
            .values(
                dedupe_key=dedupe_key,
                chat_id=chat_id,
                request_id=request_id,
                kind="client_price",
                text=text,
                reply_markup=reply_markup,
                status=TelegramOutboxStatus.pending.value,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(TelegramOutbox.id)
        )
    ).scalar_one_or_none()
    if inserted is not None and get_settings().miniapp_enabled:
        # Архив ленты мини-аппа. Флаг выключен — этот путь client_groups не трогает.
        # Запись в savepoint: сбой не откатывает цену, которая уже в outbox.
        try:
            async with session.begin_nested():
                await session.execute(
                    update(ClientGroup)
                    .where(
                        ClientGroup.chat_id == chat_id,
                        ClientGroup.closed_at.is_not(None),
                    )
                    .values(closed_at=None)
                )
        except Exception as exc:  # noqa: BLE001 - сбой архива не отменяет цену клиенту
            logger.warning(
                "miniapp reopen after client price failed chat_id={} error_type={}",
                chat_id,
                type(exc).__name__,
            )
    return inserted


def _observed_today(quote: Quote, moment: datetime, tz_name: str) -> bool:
    observed = quote.observed_at or quote.created_at
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=UTC)
    day_start, next_day_start = get_business_day_bounds(moment, tz_name)
    return day_start <= observed < next_day_start


async def _insert_published_selection(
    session: AsyncSession,
    *,
    request: Request,
    result_quote_id: int | None,
    result_supplier_id: int | None,
    purchase: Decimal | None,
    qty: int | None,
    client_price: Decimal | None,
    candidate_count: int,
    rejected: dict[str, str],
    key: str,
    reason: str,
    moment: datetime,
    selection_reason: str,
) -> int | None:
    """Insert the published row; return its id, or None when a price is already published."""
    version = await _next_selection_version(session, request.id)
    already = await session.scalar(
        select(RequestPriceSelection.id).where(
            RequestPriceSelection.request_id == request.id,
            RequestPriceSelection.status == PriceSelectionStatus.published.value,
        )
    )
    if already is not None:
        return None
    stmt = (
        pg_insert(RequestPriceSelection)
        .values(
            request_id=request.id,
            batch_id=request.batch_id,
            canonical_sku_key=request.canonical_sku_key,
            status=PriceSelectionStatus.published.value,
            selected_quote_id=result_quote_id,
            selected_supplier_id=result_supplier_id,
            purchase_unit_price=purchase,
            requested_qty=qty,
            client_unit_price=client_price,
            selection_reason=selection_reason,
            candidate_count=candidate_count,
            rejected_candidates=rejected,
            selection_version=version,
            selected_at=moment,
            idempotency_key=key,
            published_at=moment,
            publication_reason=reason,
        )
        .on_conflict_do_nothing(
            index_elements=["idempotency_key"],
            index_where=RequestPriceSelection.idempotency_key.is_not(None),
        )
        .returning(RequestPriceSelection.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_price_selection(session: AsyncSession, request_id: int) -> None:
    """Один писатель публикации на заявку до конца транзакции."""
    # hashtext → int4, а pg_advisory_xact_lock(int) неоднозначен (bigint | int,int).
    # CAST, не :: — SQLAlchemy читает «:» как начало bind-параметра.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(CAST(hashtext(:lock_key) AS bigint))"),
        {"lock_key": f"price_selection_version:{request_id}"},
    )


async def _next_selection_version(session: AsyncSession, request_id: int) -> int:
    await lock_price_selection(session, request_id)
    current = await session.scalar(
        select(RequestPriceSelection.selection_version)
        .where(RequestPriceSelection.request_id == request_id)
        .order_by(RequestPriceSelection.selection_version.desc())
        .limit(1)
    )
    return (current or 0) + 1
