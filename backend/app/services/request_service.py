"""Request creation and supplier broadcast (TECH DOC §9.1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    MessageKind,
    Request,
    RequestPriceState,
    RequestStatus,
)
from app.db.unit_of_work import commit_or_flush
from app.llm.client import (
    LLMProviderError,
    get_llm_client,
    validate_normalized_request_payload,
)
from app.parsers.cache import get_cached, set_cached
from app.parsers.canonical_sku import (
    NORMALIZER_VERSION,
    PRICE_LIST_SKU_KEY_FIELD,
    build_canonical_sku_key,
    parse_batch_line,
)
from app.parsers.request_normalizer import parse_request_text
from app.services.alert_service import notify_operators, notify_request_staff
from app.services.channel_sku_price_service import offer_channel_price_safe
from app.services.first_price_publication_service import (
    publish_parser_price_safe,
    publish_price_list_price_safe,
)
from app.services.parser_diagnostics import Reason, record_lookup_misses
from app.services.price_service import lookup_approved_price_list
from app.services.product_classifier import resolve_product_category, split_positions
from app.services.routing_service import resolve_rfq_targets
from app.services.supplier_delivery import deliver, is_queued, is_sent
from app.telegram.client import TelegramClientProtocol, TelegramSendError
from app.telegram.keyboards import CallbackData, button, inline_keyboard
from app.templates.messages_ru import render_template

_NORMALIZE_KIND = "normalize_request"

# Статусы, которые сотрудник считает «открытыми» заявками: один источник
# правды и для клавиатуры бота, и для мини-аппа.
OPEN_REQUEST_STATUSES: Final[tuple[RequestStatus, ...]] = (
    RequestStatus.open,
    RequestStatus.awaiting_answers,
    RequestStatus.priced,
    RequestStatus.bargaining,
    RequestStatus.needs_recheck,
)


async def _send_client_line(
    telegram: TelegramClientProtocol, chat_id: int, text: str
) -> None:
    """Текст только в чат, где набрали команду. Сбой не отменяет заявку."""
    try:
        await telegram.send_message(int(chat_id), text)
    except TelegramSendError as exc:
        logger.warning("client ask notice failed chat_id={}: {}", chat_id, exc)


def lookup_miss_keyboard(miss_requests: list[Request]) -> dict:
    """Кнопки «Найти цену в прайсе» для заявок без цены (reqstatus:lookup)."""
    rows = [
        [
            button(
                f"Найти цену в прайсе #{request.id}",
                cd=CallbackData(
                    namespace="reqstatus", action="lookup", arg=request.id, page=0
                ),
            )
        ]
        for request in miss_requests
    ]
    return inline_keyboard(rows)


@dataclass(frozen=True)
class CreateRequestOutcome:
    requests: list[Request]
    sent_count: int

    def __iter__(self) -> Any:
        """Backward-compatible unpack: primary request, sent_count."""
        primary = self.requests[0] if self.requests else None
        yield primary
        yield self.sent_count


async def load_request_for_employee(
    session: AsyncSession,
    *,
    request_id: int,
    employee_id: int,
    chat_id: int,
    is_private_chat: bool,
) -> Request | None:
    """
    Load request only when employee is allowed to operate it.

    Group chat: request must belong to current group.
    Private chat: request must belong to same employee.
    """
    request = await session.get(Request, request_id)
    if request is None:
        return None

    if is_private_chat:
        return request if request.employee_id == employee_id else None
    return request if request.group_chat_id == chat_id else None


async def list_open_requests_for_employee(
    session: AsyncSession,
    *,
    employee_id: int,
    limit: int = 8,
    offset: int = 0,
) -> list[Request]:
    """Открытые заявки сотрудника — список для «Мои заявки» и для мини-аппа."""
    result = await session.execute(
        select(Request)
        .where(Request.employee_id == employee_id, Request.status.in_(OPEN_REQUEST_STATUSES))
        .order_by(Request.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(result.scalars().all())


def _merge_normalized(
    deterministic: dict[str, Any],
    llm_payload: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(deterministic)
    for field in ("model", "storage", "color", "region", "sim", "qty", "condition"):
        llm_value = llm_payload.get(field)
        if llm_value is not None and llm_value != "":
            merged[field] = llm_value
    merged["confidence"] = llm_payload.get("confidence", 0.0)
    return merged


def _build_fallback_normalized(
    source_text: str,
    deterministic: dict[str, Any],
) -> dict[str, Any]:
    return {
        "model": deterministic.get("model") or source_text,
        "storage": deterministic.get("storage"),
        "color": deterministic.get("color"),
        "region": deterministic.get("region"),
        "sim": deterministic.get("sim"),
        "qty": deterministic.get("qty"),
        "condition": deterministic.get("condition"),
        "confidence": deterministic.get("confidence", 0.0),
    }


async def build_normalized_json(
    session: AsyncSession,
    source_text: str,
) -> dict[str, Any]:
    """
    Normalize employee request text: regex first, LLM second, confidence gate always.
    """
    deterministic = parse_request_text(source_text)
    settings = get_settings()
    threshold = settings.confidence_threshold

    if deterministic.get("confidence", 0.0) >= threshold:
        normalized = deterministic
    else:
        cached = await get_cached(session, kind=_NORMALIZE_KIND, raw_text=source_text)
        if cached is not None:
            parsed = validate_normalized_request_payload(cached)
            llm_payload = parsed.model_dump(mode="json")
            if parsed.confidence >= threshold and parsed.model.strip():
                normalized = _merge_normalized(deterministic, llm_payload)
            else:
                normalized = _build_fallback_normalized(source_text, deterministic)
        else:
            llm = get_llm_client()
            try:
                parsed = await llm.normalize_request(source_text)
            except LLMProviderError:
                normalized = _build_fallback_normalized(source_text, deterministic)
            else:
                llm_payload = parsed.model_dump(mode="json")
                model_used = settings.llm_model or settings.llm_provider
                await set_cached(
                    session,
                    kind=_NORMALIZE_KIND,
                    raw_text=source_text,
                    result_json=llm_payload,
                    model_used=model_used,
                )
                if parsed.confidence >= threshold and parsed.model.strip():
                    normalized = _merge_normalized(deterministic, llm_payload)
                else:
                    normalized = _build_fallback_normalized(source_text, deterministic)

    category = await resolve_product_category(session, source_text)
    normalized["category"] = category
    return normalized


async def _broadcast_request(
    session: AsyncSession,
    *,
    request: Request,
    source_text: str,
    category: str,
    telegram: TelegramClientProtocol,
) -> tuple[int, list[str]]:
    targets, skipped_no_categories = await resolve_rfq_targets(session, category=category)
    sent_count = 0
    failed_lines: list[str] = []

    if skipped_no_categories:
        names = ", ".join(f"{s.name} (#{s.id})" for s in skipped_no_categories)
        await notify_operators(
            session,
            render_template(
                "alert_suppliers_without_categories",
                names=names,
            ),
            telegram=telegram,
        )

    if category == "unknown":
        await notify_operators(
            session,
            render_template(
                "alert_unknown_product_category",
                request_id=request.id,
                source_text=source_text,
            ),
            telegram=telegram,
        )
        return 0, failed_lines

    if not targets:
        await notify_operators(
            session,
            render_template(
                "alert_no_suppliers_for_category",
                request_id=request.id,
                category=category,
                source_text=source_text,
            ),
            telegram=telegram,
        )
        return 0, failed_lines

    for target in targets:
        supplier = target.supplier
        text = render_template(
            "ask",
            request_id=request.id,
            source_text=source_text,
        )
        outbound = await deliver(
            session,
            telegram,
            supplier_id=supplier.id,
            chat_id=target.chat_id,
            text=text,
            kind=MessageKind.ask,
            request_id=request.id,
            business_connection_id=target.business_connection_id,
        )
        if is_sent(outbound) or is_queued(outbound):
            # A5: в outbox-режиме pending — запланированная доставка, не провал
            sent_count += 1
            from app.application.supplier_rebind import retry_unbound_supplier_prices

            try:
                await retry_unbound_supplier_prices(
                    session, supplier=supplier, telegram=telegram
                )
            except Exception as exc:
                logger.warning(
                    "rebind_unbound failed supplier_id={} request_id={}: {}",
                    supplier.id,
                    request.id,
                    exc,
                )
        else:
            logger.warning(
                "Failed to send ask to supplier_id={} chat_id={}: {}",
                supplier.id,
                target.chat_id,
                outbound.error_text,
            )
            failed_lines.append(
                f"{supplier.name} (#{supplier.id}): {outbound.error_text or 'send_failed'}"
            )
    return sent_count, failed_lines


async def create_request(
    session: AsyncSession,
    *,
    group_chat_id: int,
    employee_id: int,
    source_text: str,
    telegram: TelegramClientProtocol,
    reply_chat_id: int | None = None,
    price_list_sku_key: str | None = None,
) -> CreateRequestOutcome:
    """
    Create one or more requests (multi-position split), broadcast ``ask``.

    Commits before Telegram sends.
    """
    segments = split_positions(source_text)
    exact_sku_key = (price_list_sku_key or "").strip() or None
    if exact_sku_key and len(segments) != 1:
        logger.warning(
            "create_request: точный ключ прайса отброшен — заявка разбита на {} позиций",
            len(segments),
        )
        exact_sku_key = None
    created: list[Request] = []
    total_sent = 0
    rfq_off = not get_settings().supplier_rfq_enabled
    misses: list[tuple[Request, Reason]] = []

    # A3: мультипозиционная заявка сразу получает подтверждение приёма;
    # нормализация и рассылка идут дальше (в async-режиме — в worker).
    # В режиме «цены из прайса» итоговый ответ уходит одной сводкой после поиска.
    if len(segments) > 1 and not rfq_off:
        await notify_request_staff(
            session,
            employee_id=employee_id,
            client_group_id=group_chat_id,
            text=render_template("ask_accepted_multi", count=len(segments)),
            telegram=telegram,
            reply_chat_id=reply_chat_id,
        )

    for segment in segments:
        normalized_json = await build_normalized_json(session, segment)
        category = str(normalized_json.get("category") or "unknown")
        attrs = parse_batch_line(segment)
        sku_key = build_canonical_sku_key(attrs)
        if exact_sku_key:
            normalized_json[PRICE_LIST_SKU_KEY_FIELD] = exact_sku_key
        request = Request(
            group_chat_id=group_chat_id,
            employee_id=employee_id,
            source_text=segment,
            normalized_json=normalized_json,
            canonical_sku_key=sku_key,
            normalizer_version=NORMALIZER_VERSION if sku_key else None,
            requested_qty=attrs.quantity,
            status=RequestStatus.open,
        )
        session.add(request)
        await session.flush()
        created.append(request)

    await commit_or_flush(session)

    client_chat = int(reply_chat_id if reply_chat_id is not None else group_chat_id)
    if rfq_off and created:
        await _send_client_line(
            telegram, client_chat, render_template("ask_accepted")
        )

    for request in created:
        category = str((request.normalized_json or {}).get("category") or "unknown")
        if rfq_off:
            if not get_settings().price_list_instant_answer_enabled:
                request.price_state = RequestPriceState.unresolved
                continue
            if await publish_price_list_price_safe(session, request):
                continue
            if request.price_state == RequestPriceState.published:
                continue
            lookup = await lookup_approved_price_list(
                session,
                canonical_sku_key=request.canonical_sku_key or "",
                price_list_sku_key=exact_sku_key,
            )
            if lookup.reason is None:
                continue
            if get_settings().auto_publish_first_valid_price:
                parser_outcome, _ = await publish_parser_price_safe(session, request)
                if parser_outcome in {"sent", "already"}:
                    continue
                if request.price_state == RequestPriceState.published:
                    continue
            reason = lookup.reason
            request.price_state = RequestPriceState.unresolved
            misses.append((request, reason))
            continue
        if await publish_price_list_price_safe(session, request):
            continue
        await offer_channel_price_safe(session, request, telegram=telegram)
        sent_count, failed_lines = await _broadcast_request(
            session,
            request=request,
            source_text=request.source_text,
            category=category,
            telegram=telegram,
        )
        total_sent += sent_count
        if sent_count >= 1:
            request.status = RequestStatus.awaiting_answers
        elif failed_lines:
            # A5: карточка «RFQ не доставлен» только когда были попытки и все упали.
            # «Категория неизвестна» и «нет поставщиков» уже получили свой алерт
            # и остаются open — повторять рассылку там нечего.
            request.status = RequestStatus.needs_recheck
            from app.services.request_card_service import (
                render_request_card,
                request_card_keyboard,
            )

            await notify_request_staff(
                session,
                employee_id=request.employee_id,
                client_group_id=int(request.group_chat_id),
                text=render_template("ask_delivery_zero", request_id=request.id)
                + "\n"
                + await render_request_card(session, request),
                telegram=telegram,
                reply_markup=request_card_keyboard(request),
                reply_chat_id=reply_chat_id,
            )
        if failed_lines:
            await notify_request_staff(
                session,
                employee_id=request.employee_id,
                client_group_id=int(request.group_chat_id),
                text=render_template(
                    "supplier_delivery_failed",
                    request_id=request.id,
                    kind="ask",
                    failed_block="\n".join(failed_lines),
                ),
                telegram=telegram,
                reply_chat_id=reply_chat_id,
            )

    if rfq_off:
        # Клиенту — короткая фраза. Причина и кнопки только сотруднику и операторам.
        published = [
            item
            for item in created
            if item.price_state == RequestPriceState.published
        ]
        if misses:
            await record_lookup_misses(session, telegram, misses)
            lines_block = "\n".join(
                render_template(
                    "ask_lookup_miss_line",
                    request_id=miss_request.id,
                    source_text=miss_request.source_text,
                    reason_text=reason.plain(),
                )
                for miss_request, reason in misses
            )
            await notify_request_staff(
                session,
                employee_id=employee_id,
                client_group_id=group_chat_id,
                text=render_template("ask_lookup_miss", lines_block=lines_block),
                telegram=telegram,
                reply_markup=lookup_miss_keyboard([item for item, _ in misses]),
            )
            await _send_client_line(
                telegram,
                client_chat,
                render_template(
                    "ask_client_no_price"
                    if not published
                    else "ask_client_partial_no_price"
                ),
            )
        elif created and published and len(published) == len(created):
            if len(created) == 1:
                ack = render_template("ask_price_list_answered", request_id=created[0].id)
            else:
                ids = ", ".join(f"#{item.id}" for item in created)
                ack = render_template("ask_price_list_answered_multi", request_ids=ids)
            await notify_request_staff(
                session,
                employee_id=employee_id,
                client_group_id=group_chat_id,
                text=ack,
                telegram=telegram,
            )
        elif created:
            await _send_client_line(
                telegram, client_chat, render_template("ask_client_no_price")
            )

    await session.flush()
    return CreateRequestOutcome(requests=created, sent_count=total_sent)
