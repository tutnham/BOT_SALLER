"""Employee-facing request status card and the paginated "all prices" view."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import (
    ParsedItem,
    PriceSelectionStatus,
    Quote,
    RawPrice,
    Request,
    RequestPriceSelection,
    RequestPriceState,
    RequestStatus,
    Supplier,
)
from app.services.best_quote_service import select_best_quote_for_request
from app.services.request_status_service import load_request_rfq_counters
from app.telegram.keyboards import CallbackData, button, inline_keyboard
from app.templates.messages_ru import format_supplier_label, render_template

PAGE_SIZE = 5
_BOT_PRICE_KINDS = ("supplier_bot_feed", "supplier_bot_business", "supplier_bot_click")

_REJECT_LABELS = {
    "low_confidence": "низкая уверенность",
    "stale_quote": "цена не за сегодня",
    "insufficient_qty": "не хватает количества",
    "price_out_of_sanity": "цена вне допустимого диапазона",
    "supplier_inactive": "поставщик выключен",
    "not_available": "нет в наличии",
    "no_price": "нет цены",
    "request_closed": "заявка закрыта",
    "supplier_missing": "поставщик не найден",
    "sku_mismatch": "другой товар",
}


def format_supplier_quote_lines(quotes: list[Quote]) -> str:
    """Purchase price per supplier. Caller decides the empty-state text."""
    lines: list[str] = []
    for quote in quotes:
        supplier_label = format_supplier_label(
            quote.supplier.name if quote.supplier else None, quote.supplier_id
        )
        price = quote.price_initial
        price_text = f"{price} ₽" if price is not None else "—"
        qty_text = str(quote.qty) if quote.qty is not None else "—"
        if quote.available is True:
            avail_text = "есть"
        elif quote.available is False:
            avail_text = "нет"
        else:
            avail_text = "—"
        lines.append(
            f"- {supplier_label}: {price_text}, кол-во {qty_text}, наличие: {avail_text}"
        )
    return "\n".join(lines)


async def request_quotes_block(session: AsyncSession, request_id: int) -> str:
    result = await session.execute(
        select(Quote)
        .where(Quote.request_id == request_id)
        .options(selectinload(Quote.supplier))
        .order_by(Quote.price_initial.asc(), Quote.id.asc())
    )
    quotes = list(result.scalars().all())
    if not quotes:
        return "Цен от поставщиков ещё нет"
    return format_supplier_quote_lines(quotes)


async def load_published_selection(
    session: AsyncSession, request_id: int
) -> RequestPriceSelection | None:
    return await session.scalar(
        select(RequestPriceSelection)
        .where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == PriceSelectionStatus.published.value,
        )
        .order_by(RequestPriceSelection.id.desc())
        .limit(1)
    )


def _source_handle(value: str | None) -> str | None:
    handle = str(value or "").strip()
    if not handle:
        return None
    if not handle.startswith("@"):
        handle = f"@{handle}"
    return handle


async def _published_origin_label(
    session: AsyncSession,
    request_id: int,
    selection: RequestPriceSelection,
    supplier: Supplier | None,
) -> str:
    """Бот, с которого взята цена, иначе канал этого поставщика."""
    request = await session.get(Request, request_id)
    sku = ""
    if request is not None and isinstance(request.normalized_json, dict):
        sku = str(request.normalized_json.get("price_list_sku_key") or "").strip()
    if supplier is not None and sku and selection.purchase_unit_price is not None:
        source_key = await session.scalar(
            select(RawPrice.source_key)
            .join(ParsedItem, ParsedItem.raw_price_id == RawPrice.id)
            .where(
                RawPrice.supplier_id == supplier.id,
                RawPrice.source_kind.in_(_BOT_PRICE_KINDS),
                ParsedItem.sku_key == sku,
                ParsedItem.price == selection.purchase_unit_price,
            )
            .order_by(RawPrice.id.desc())
            .limit(1)
        )
        handle = _source_handle(source_key)
        if handle is not None:
            return handle
    if supplier is not None:
        channel = _source_handle(supplier.price_channel_username)
        if channel is not None:
            return channel
    return format_supplier_label(
        supplier.name if supplier is not None else None,
        selection.selected_supplier_id,
    )


async def format_published_price(session: AsyncSession, request_id: int) -> str | None:
    """Закуп без наценки, источник цены и цена продажи из опубликованной цены."""
    selection = await load_published_selection(session, request_id)
    if selection is None or selection.purchase_unit_price is None:
        return None
    supplier = None
    if selection.selected_supplier_id is not None:
        supplier = await session.get(Supplier, selection.selected_supplier_id)
    label = await _published_origin_label(session, request_id, selection, supplier)
    sale = (
        f"{selection.client_unit_price} ₽"
        if selection.client_unit_price is not None
        else "—"
    )
    return (
        f"Закуп: {selection.purchase_unit_price} ₽, без наценки\n"
        f"От кого: {label}\n"
        f"Цена продажи: {sale}"
    )


async def render_admin_request_detail(
    session: AsyncSession,
    request: Request,
    *,
    status_label: str,
) -> str:
    quotes = await request_quotes_block(session, request.id)
    published = await format_published_price(session, request.id)
    if published:
        quotes = published if quotes == "Цен от поставщиков ещё нет" else f"{quotes}\n{published}"
    return render_template(
        "admin_request_detail",
        request_id=request.id,
        status_label=status_label,
        source_text=request.source_text or "—",
        quotes_block=quotes,
    )


async def render_request_card(session: AsyncSession, request: Request) -> str:
    from app.config import get_settings

    published = await _published(session, request.id)
    if not get_settings().supplier_rfq_enabled:
        # RFQ выключен: счётчиков рассылки нет, цена приходит из прайса.
        if published is not None and published.client_unit_price is not None:
            when = published.published_at.strftime("%H:%M") if published.published_at else "—"
            return (
                f"Цена из прайса отправлена клиенту: {published.client_unit_price} ₽ в {when}"
            )
        return "Клиенту ещё не отправлено"

    counters = await load_request_rfq_counters(session, request.id)
    best = await select_best_quote_for_request(session, request.id)

    lines = [
        f"Отправлено: {counters.sent_count} · доставлено: {counters.delivered_count}",
        f"Ответили: {counters.replied_count} · с ценой: {counters.quoted_count} · "
        f"на проверке: {counters.pending_review_count}",
    ]
    if published is not None and published.client_unit_price is not None:
        when = published.published_at.strftime("%H:%M") if published.published_at else "—"
        lines.append(f"Клиенту отправлено: {published.client_unit_price} ₽ в {when}")
    else:
        lines.append("Клиенту ещё не отправлено")
        if best.rejected_candidate_reasons:
            reasons = ", ".join(
                sorted(
                    {
                        _REJECT_LABELS.get(reason, reason)
                        for reason in best.rejected_candidate_reasons.values()
                    }
                )
            )
            lines.append(f"Не опубликовано: {reasons}")
    if best.purchase_unit_price is not None:
        lines.append(
            f"Лучшая закупочная: {best.purchase_unit_price} ₽ · "
            f"для клиента: {best.client_unit_price} ₽"
        )
    return "\n".join(lines)


def request_card_keyboard(request: Request) -> dict:
    from app.config import get_settings

    rows: list[list[dict]] = [
        [
            button("Все цены", cd=CallbackData(namespace="reqstatus", action="prices", arg=request.id)),
            button("Обновить", cd=CallbackData(namespace="reqstatus", action="refresh", arg=request.id)),
        ]
    ]
    if request.status not in (RequestStatus.closed, RequestStatus.cancelled):
        if get_settings().supplier_rfq_enabled:
            rows.append(
                [button("Проверить парсер",
                        cd=CallbackData(namespace="reqstatus", action="parser", arg=request.id))]
            )
            rows.append(
                [
                    button("Отправить новую цену",
                           cd=CallbackData(namespace="reprice", action="ask", arg=request.id)),
                    button("Торг", cd=CallbackData(namespace="reqstatus", action="bargain", arg=request.id)),
                ]
            )
            rows.append(
                [
                    button("Перепроверить",
                           cd=CallbackData(namespace="reqstatus", action="recheck", arg=request.id)),
                    button("Зафиксировать сделку",
                           cd=CallbackData(namespace="reqstatus", action="deal", arg=request.id)),
                ]
            )
            if request.status is RequestStatus.needs_recheck:
                # A5: повтор рассылки RFQ после нулевой доставки
                rows.append(
                    [
                        button("Повторить рассылку",
                               cd=CallbackData(namespace="reqstatus", action="resend", arg=request.id)),
                    ]
                )
        else:
            rows.append(
                [button("Проверить парсер",
                        cd=CallbackData(namespace="reqstatus", action="parser", arg=request.id))]
            )
            if request.price_state != RequestPriceState.published.value:
                rows.append(
                    [button("Найти цену в прайсе",
                            cd=CallbackData(namespace="reqstatus", action="lookup", arg=request.id))]
                )
            rows.append(
                [button("Зафиксировать сделку",
                        cd=CallbackData(namespace="reqstatus", action="deal", arg=request.id))]
            )
    rows.append(
        [button("Закрыть", cd=CallbackData(namespace="reqstatus", action="close", arg=request.id))]
    )
    return inline_keyboard(rows)


async def render_all_prices(session: AsyncSession, request_id: int, *, page: int) -> str:
    result = await session.execute(
        select(Quote)
        .where(Quote.request_id == request_id)
        .options(selectinload(Quote.supplier))
        .order_by(Quote.price_initial.asc(), Quote.observed_at.asc(), Quote.id.asc())
    )
    quotes = list(result.scalars().all())
    published = await _published(session, request_id)
    best = await select_best_quote_for_request(session, request_id)

    valid = [q for q in quotes if q.confidence is None or q.confidence >= 0.75]
    review = [q for q in quotes if q not in valid]

    start = page * PAGE_SIZE
    chunk = valid[start : start + PAGE_SIZE]
    lines = [f"Цены по заявке #{request_id} (стр. {page + 1})"]
    if not chunk:
        lines.append("Нет цен")
    for quote in chunk:
        marks = []
        if published is not None and quote.id == published.selected_quote_id:
            marks.append("отправлена клиенту")
        if quote.id == best.selected_quote_id:
            marks.append("текущая лучшая")
        suffix = f" ({', '.join(marks)})" if marks else ""
        supplier_name = quote.supplier.name if quote.supplier is not None else "—"
        lines.append(f"{_price(quote)} ₽ — {supplier_name}{suffix}")
    if review:
        lines.append("Требуют проверки:")
        for quote in review:
            lines.append(f"{_price(quote)} ₽ — низкая уверенность")
    return "\n".join(lines)


def _price(quote: Quote) -> Decimal:
    return quote.price_bargain or quote.price_initial or Decimal("0")


async def _published(session: AsyncSession, request_id: int) -> RequestPriceSelection | None:
    result = await session.scalar(
        select(RequestPriceSelection).where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == PriceSelectionStatus.published.value,
        )
    )
    return result
