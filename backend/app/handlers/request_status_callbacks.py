"""Callbacks for the request status card."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Request, RequestPriceState, RequestStatus
from app.services.request_card_service import (
    render_all_prices,
    render_request_card,
    request_card_keyboard,
)
from app.telegram.client import TelegramClientProtocol
from app.telegram.keyboards import CallbackData, button, inline_keyboard
from app.templates.messages_ru import render_template
from app.utils.whitelist import get_employee_by_telegram_id, get_owner_by_telegram_id


async def handle_request_status_callback(
    session: AsyncSession,
    callback_query: dict[str, Any],
    *,
    telegram: TelegramClientProtocol,
) -> str:
    from_user = callback_query.get("from") or {}
    from_id_raw = from_user.get("id")
    if from_id_raw is None:
        return "ignored"
    from_id = int(from_id_raw)
    callback_id = callback_query.get("id", "")

    owner = await get_owner_by_telegram_id(session, from_id)
    employee = await get_employee_by_telegram_id(session, from_id)
    message = callback_query.get("message") or {}
    chat = message.get("chat") or {}
    source_chat_id = int(chat.get("id") or from_id)
    message_id = message.get("message_id")

    if owner is None and employee is None:
        await telegram.answer_callback_query(
            callback_id, text=render_template("access_denied")
        )
        return "ignored"

    cd = CallbackData.decode(callback_query.get("data"))
    if cd is None or cd.namespace != "reqstatus":
        if callback_id:
            await telegram.answer_callback_query(
                callback_id, text=render_template("button_stale")
            )
        return "ignored"
    request = await session.get(Request, cd.arg)
    if request is None:
        await telegram.answer_callback_query(callback_id, text="Заявка не найдена")
        return "ignored"

    chat_type = str(chat.get("type") or "")
    # Карточка заявки содержит закуп и имена поставщиков. В беседу заказчика её не пишем.
    if chat_type in {"group", "supergroup"} or source_chat_id < 0:
        chat_id = from_id
    else:
        chat_id = source_chat_id

    if cd.action == "dialog_cancel":
        from app.services import admin_service

        await admin_service.clear_dialog(session, from_id)
        await telegram.answer_callback_query(callback_id)
        await _show_card(
            telegram,
            session,
            request,
            chat_id=chat_id,
            source_chat_id=source_chat_id,
            message_id=message_id,
        )
        return "ok"

    if cd.action == "prices":
        await telegram.answer_callback_query(callback_id)
        await telegram.send_message(
            chat_id, await render_all_prices(session, request.id, page=cd.page)
        )
        return "ok"

    if cd.action == "refresh":
        await telegram.answer_callback_query(callback_id)
        await _show_card(
            telegram,
            session,
            request,
            chat_id=chat_id,
            source_chat_id=source_chat_id,
            message_id=message_id,
        )
        return "ok"

    if cd.action == "close":
        if request.status in (RequestStatus.closed, RequestStatus.cancelled):
            await telegram.answer_callback_query(callback_id, text="Уже закрыта")
            return "ok"
        await telegram.answer_callback_query(callback_id)
        await _edit_or_send(
            telegram,
            chat_id=chat_id,
            source_chat_id=source_chat_id,
            message_id=message_id,
            text=render_template("close_confirm", request_id=request.id),
            reply_markup=inline_keyboard(
                [
                    [
                        button(
                            "Да, закрыть",
                            cd=CallbackData(
                                namespace="reqstatus", action="close_yes", arg=request.id
                            ),
                        )
                    ],
                    [
                        button(
                            "Нет",
                            cd=CallbackData(
                                namespace="reqstatus", action="refresh", arg=request.id
                            ),
                        )
                    ],
                ]
            ),
        )
        return "ok"

    if cd.action == "close_yes":
        if request.status in (RequestStatus.closed, RequestStatus.cancelled):
            await telegram.answer_callback_query(callback_id, text="Уже закрыта")
            return "ok"
        request.status = RequestStatus.closed
        await session.flush()
        await telegram.answer_callback_query(callback_id, text="Заявка закрыта")
        await _show_card(
            telegram,
            session,
            request,
            chat_id=chat_id,
            source_chat_id=source_chat_id,
            message_id=message_id,
        )
        return "ok"

    if cd.action == "resend":
        # A5: повтор рассылки RFQ после нулевой доставки.
        from app.config import get_settings

        if not get_settings().supplier_rfq_enabled:
            await telegram.answer_callback_query(callback_id, text="Рассылка поставщикам отключена")
            await telegram.send_message(
                chat_id,
                await render_request_card(session, request),
                reply_markup=request_card_keyboard(request),
            )
            return "ok"
        if request.status in (RequestStatus.closed, RequestStatus.cancelled):
            await telegram.answer_callback_query(callback_id, text="Заявка закрыта")
            return "ok"
        from app.services.request_service import _broadcast_request

        category = str((request.normalized_json or {}).get("category") or "unknown")
        sent_count, _failed_lines = await _broadcast_request(
            session,
            request=request,
            source_text=request.source_text,
            category=category,
            telegram=telegram,
        )
        if sent_count >= 1:
            request.status = RequestStatus.awaiting_answers
        await session.flush()
        await telegram.answer_callback_query(
            callback_id,
            text=f"Отправлено: {sent_count}" if sent_count else "Доставка снова не удалась",
        )
        await telegram.send_message(
            chat_id,
            await render_request_card(session, request),
            reply_markup=request_card_keyboard(request),
        )
        return "ok"

    if cd.action == "parser":
        if request.status in (RequestStatus.closed, RequestStatus.cancelled):
            await telegram.answer_callback_query(callback_id, text="Заявка закрыта")
            return "ok"
        from app.services.first_price_publication_service import publish_parser_price_safe

        outcome, cheaper_note = await publish_parser_price_safe(session, request)
        template = {
            "sent": "parser_price_sent",
            "already": "parser_price_already",
        }.get(outcome, "parser_price_missing")
        notice = render_template(template, request_id=request.id)
        if cheaper_note:
            notice = f"{notice}\n{cheaper_note}"
        await telegram.answer_callback_query(callback_id, text=notice[:200])
        await telegram.send_message(
            chat_id,
            notice + "\n" + await render_request_card(session, request),
            reply_markup=request_card_keyboard(request),
        )
        return "ok"

    if cd.action == "lookup":
        # Повторный поиск цены в утверждённом прайсе по кнопке на сводке промахов.
        if request.status in (RequestStatus.closed, RequestStatus.cancelled):
            await telegram.answer_callback_query(callback_id, text="Заявка закрыта")
            return "ok"
        from app.parsers.canonical_sku import price_list_sku_key_from_normalized
        from app.services.first_price_publication_service import (
            publish_price_list_price_safe,
        )
        from app.services.parser_diagnostics import record_lookup_misses
        from app.services.price_service import lookup_approved_price_list

        published = await publish_price_list_price_safe(session, request)
        if published or request.price_state == RequestPriceState.published:
            await telegram.answer_callback_query(
                callback_id,
                text="Цена отправлена клиенту" if published else "Цена уже отправлена клиенту",
            )
        else:
            lookup = await lookup_approved_price_list(
                session,
                canonical_sku_key=request.canonical_sku_key or "",
                price_list_sku_key=price_list_sku_key_from_normalized(request.normalized_json),
            )
            if lookup.reason is None:
                await telegram.answer_callback_query(callback_id, text="Цена уже отправлена клиенту")
            else:
                reason = lookup.reason
                await record_lookup_misses(session, telegram, [(request, reason)])
                await telegram.answer_callback_query(
                    callback_id,
                    text=render_template(
                        "price_lookup_again",
                        request_id=request.id,
                        reason_text=reason.plain(),
                    )[:200],
                )
        await telegram.send_message(
            chat_id,
            await render_request_card(session, request),
            reply_markup=request_card_keyboard(request),
        )
        return "ok"

    if cd.action in {"deal", "deal_ok", "deal_custom", "bargain", "recheck"}:
        from app.config import get_settings

        from app.handlers.employee_home import (
            begin_price_dialog,
            run_request_recheck,
            show_deal_choices,
        )

        rfq = get_settings().supplier_rfq_enabled
        if cd.action in {"bargain", "recheck"} and not rfq:
            notice = render_template("rfq_disabled")
            await telegram.answer_callback_query(callback_id, text=notice[:200])
            await telegram.send_message(chat_id, notice)
            return "ok"
        if cd.action == "recheck":
            await telegram.answer_callback_query(callback_id)
            await run_request_recheck(
                session, request_id=request.id, chat_id=chat_id, telegram=telegram
            )
            return "ok"
        if cd.action == "bargain":
            if employee is None:
                await telegram.answer_callback_query(callback_id, text="Доступно сотруднику")
                return "ok"
            await telegram.answer_callback_query(callback_id)
            await begin_price_dialog(
                session,
                telegram_id=from_id,
                chat_id=chat_id,
                request_id=request.id,
                kind="req_bargain",
                employee_id=employee.id,
                telegram=telegram,
            )
            return "ok"
        if cd.action == "deal" and not rfq:
            await telegram.answer_callback_query(callback_id)
            await show_deal_choices(
                session,
                telegram,
                chat_id,
                request,
                namespace="reqstatus",
                message_id=int(message_id) if message_id and chat_id == source_chat_id else None,
            )
            return "ok"
        if cd.action == "deal_custom" or (cd.action == "deal" and rfq):
            actor_id = employee.id if employee is not None else request.employee_id
            if actor_id is None:
                await telegram.answer_callback_query(callback_id, text="Доступно сотруднику")
                return "ok"
            await telegram.answer_callback_query(callback_id)
            await begin_price_dialog(
                session,
                telegram_id=from_id,
                chat_id=chat_id,
                request_id=request.id,
                kind="req_deal",
                employee_id=actor_id,
                telegram=telegram,
            )
            return "ok"
        if cd.action == "deal_ok":
            from app.services.deal_service import (
                DealAlreadyExistsError,
                DealNoPriceSourceError,
                RequestNotOpenError,
                create_deal_from_selection,
            )

            await telegram.answer_callback_query(callback_id)
            try:
                await create_deal_from_selection(session, request_id=request.id)
            except DealNoPriceSourceError:
                notice = render_template("deal_no_price_source", request_id=request.id)
            except DealAlreadyExistsError:
                notice = render_template("deal_already_exists", request_id=request.id)
            except RequestNotOpenError:
                notice = render_template("request_not_open", request_id=request.id)
            else:
                notice = "Сделка зафиксирована"
            await session.refresh(request)
            await _show_card(
                telegram,
                session,
                request,
                chat_id=chat_id,
                source_chat_id=source_chat_id,
                message_id=message_id,
                notice=notice,
            )
            return "ok"

    await telegram.answer_callback_query(
        callback_id, text="Используйте команду в чате"
    )
    return "ok"


async def _show_card(
    telegram: TelegramClientProtocol,
    session: AsyncSession,
    request: Request,
    *,
    chat_id: int,
    source_chat_id: int,
    message_id: int | None,
    notice: str | None = None,
) -> None:
    text = await render_request_card(session, request)
    if notice:
        text = f"{notice}\n{text}"
    await _edit_or_send(
        telegram,
        chat_id=chat_id,
        source_chat_id=source_chat_id,
        message_id=message_id,
        text=text,
        reply_markup=request_card_keyboard(request),
    )


async def _edit_or_send(
    telegram: TelegramClientProtocol,
    *,
    chat_id: int,
    source_chat_id: int,
    message_id: int | None,
    text: str,
    reply_markup: dict[str, Any] | None,
) -> None:
    if message_id is not None and chat_id == source_chat_id:
        try:
            await telegram.edit_message_text(
                chat_id, int(message_id), text, reply_markup=reply_markup
            )
            return
        except Exception:
            pass
    await telegram.send_message(chat_id, text, reply_markup=reply_markup)
