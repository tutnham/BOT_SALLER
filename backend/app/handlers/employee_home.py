"""Button home for employees: new request and own open requests."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    ClientGroup,
    Request,
    RequestPriceState,
)
from app.services import admin_service
from app.services.bargain_service import start_bargain
from app.services.deal_service import SupplierNotFoundError, create_deal
from app.services.price_actor_service import resolve_manual_price_supplier
from app.services.recheck_service import RECHECK_HOURS_DEFAULT, schedule_recheck
from app.services.request_card_service import render_admin_request_detail
from app.services.request_service import (
    create_request,
    list_open_requests_for_employee,
    load_request_for_employee,
)
from app.telegram.client import TelegramClientProtocol
from app.telegram.home_buttons import (
    EMP_COLLECTED_PRICES,
    EMP_MENU,
    EMP_MY_REQUESTS,
    EMP_NEW_REQUEST,
    EMP_PENDING_REPLIES,
    EMPLOYEE_BUTTONS,
    HELP_BUTTON,
)
from app.telegram.keyboards import CallbackData, button, cancel_row, inline_keyboard, paginated_keyboard
from app.templates.messages_ru import format_supplier_label, render_template

_AWAIT_ASK = "emp_await_ask"
_AWAIT_PRICE = "emp_await_price"


_PAGE_SIZE = 8


def _emp_button(text: str, action: str, arg: int = 0, page: int = 0) -> dict:
    return button(text, cd=CallbackData(namespace="emp", action=action, arg=arg, page=page))


def _prompt_markup() -> dict:
    return inline_keyboard([cancel_row("emp")])


async def _show(
    telegram: TelegramClientProtocol,
    chat_id: int,
    text: str,
    reply_markup: dict | None = None,
    message_id: int | None = None,
) -> None:
    if message_id is not None:
        try:
            await telegram.edit_message_text(
                chat_id, int(message_id), text, reply_markup=reply_markup
            )
            return
        except Exception:
            pass
    await telegram.send_message(chat_id, text, reply_markup=reply_markup)


async def employee_waiting_text(session: AsyncSession, telegram_id: int) -> bool:
    dialog = await admin_service.get_dialog(session, telegram_id)
    return dialog is not None and dialog.state in {_AWAIT_ASK, _AWAIT_PRICE}


async def handle_employee_home_text(
    session: AsyncSession,
    message: dict,
    *,
    chat_id: int,
    employee_id: int,
    telegram_id: int,
    is_private_chat: bool,
    telegram: TelegramClientProtocol,
) -> bool:
    """Handle reply-keyboard labels and follow-up text. True if consumed."""
    text = (message.get("text") or message.get("caption") or "").strip()
    dialog = await admin_service.get_dialog(session, telegram_id)
    if dialog is not None and text in EMPLOYEE_BUTTONS:
        await admin_service.clear_dialog(session, telegram_id)
        dialog = None
    if dialog is not None and dialog.state == _AWAIT_ASK and text and text not in EMPLOYEE_BUTTONS:
        group_chat_id = int((dialog.payload or {}).get("group_chat_id") or 0)
        await admin_service.clear_dialog(session, telegram_id)
        if group_chat_id == 0:
            await telegram.send_message(chat_id, render_template("employee_no_client_group"))
            return True
        from app.db.unit_of_work import commit_or_flush
        from app.handlers.batch_callbacks import send_batch_preview
        from app.services.batch_request_service import (
            create_draft_batch,
            should_use_batch_flow,
        )

        if should_use_batch_flow(text):
            batch = await create_draft_batch(
                session,
                group_chat_id=group_chat_id,
                employee_id=employee_id,
                source_text=text,
            )
            await commit_or_flush(session)
            await send_batch_preview(
                session,
                batch_id=batch.id,
                chat_id=chat_id,
                telegram=telegram,
            )
            return True
        await create_request(
            session,
            group_chat_id=group_chat_id,
            employee_id=employee_id,
            source_text=text,
            telegram=telegram,
            reply_chat_id=chat_id,
        )
        return True

    if dialog is not None and dialog.state == _AWAIT_PRICE and text and text not in EMPLOYEE_BUTTONS:
        accepted = await _apply_price_text(
            session,
            text=text,
            payload=dialog.payload or {},
            chat_id=chat_id,
            employee_id=int((dialog.payload or {}).get("employee_id") or employee_id),
            is_private_chat=is_private_chat,
            telegram=telegram,
        )
        if accepted:
            await admin_service.clear_dialog(session, telegram_id)
        return True

    if text == EMP_MENU:
        await _send_employee_menu(telegram, chat_id)
        return True

    if text == HELP_BUTTON:
        help_key = "help_rfq_off" if not get_settings().supplier_rfq_enabled else "help"
        await telegram.send_message(chat_id, render_template(help_key))
        return True

    if text == EMP_NEW_REQUEST:
        await _begin_new_request(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            is_private_chat=is_private_chat,
            telegram=telegram,
        )
        return True

    if text == EMP_MY_REQUESTS:
        await _send_my_requests(
            session,
            employee_id=employee_id,
            chat_id=chat_id,
            telegram=telegram,
        )
        return True

    if text == EMP_COLLECTED_PRICES:
        from app.services.price_service import send_collected_prices

        await send_collected_prices(session, telegram, chat_id, namespace="emp")
        return True

    if text == EMP_PENDING_REPLIES:
        if not get_settings().supplier_rfq_enabled:
            await telegram.send_message(chat_id, render_template("rfq_disabled"))
            return True
        from app.handlers.employee_inbox import send_pending_inbox
        from app.utils.whitelist import get_employee_by_telegram_id

        employee = await get_employee_by_telegram_id(session, telegram_id)
        if employee is None:
            return True
        await send_pending_inbox(
            session,
            chat_id=chat_id,
            telegram=telegram,
            employee=employee,
            is_owner=False,
        )
        return True

    return False


async def handle_employee_callback(
    session: AsyncSession,
    callback_query: dict,
    *,
    telegram: TelegramClientProtocol,
) -> str:
    from_user = callback_query.get("from") or {}
    telegram_id = int(from_user.get("id") or 0)
    callback_id = callback_query.get("id", "")
    message = callback_query.get("message") or {}
    chat_id = int((message.get("chat") or {}).get("id") or 0)
    raw_message_id = message.get("message_id")
    message_id = int(raw_message_id) if raw_message_id else None
    data = CallbackData.decode(callback_query.get("data"))
    if data is None or data.namespace != "emp":
        return "ignored"

    from app.utils.whitelist import get_employee_by_telegram_id

    employee = await get_employee_by_telegram_id(session, telegram_id, require_active=True)
    if employee is None:
        await telegram.answer_callback_query(
            callback_id, text=render_template("access_denied")
        )
        return "ignored"
    await telegram.answer_callback_query(callback_id)

    if data.action == "menu_new":
        await _begin_new_request(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            is_private_chat=str((message.get("chat") or {}).get("type") or "") == "private",
            telegram=telegram,
        )
        return "ok"

    if data.action in {"menu_requests", "menu_home", "dialog_cancel"}:
        if data.action == "dialog_cancel":
            await admin_service.clear_dialog(session, telegram_id)
        if data.action == "menu_home" or data.action == "dialog_cancel":
            await _send_employee_menu(telegram, chat_id, message_id=message_id)
            return "ok"
        await _send_my_requests(
            session,
            employee_id=employee.id,
            chat_id=chat_id,
            telegram=telegram,
            page=data.page,
            message_id=message_id,
        )
        return "ok"

    if data.action == "menu_pending":
        if not get_settings().supplier_rfq_enabled:
            await telegram.send_message(chat_id, render_template("rfq_disabled"))
            return "ok"
        from app.handlers.employee_inbox import send_pending_inbox

        await send_pending_inbox(
            session,
            chat_id=chat_id,
            telegram=telegram,
            employee=employee,
            is_owner=False,
        )
        return "ok"

    if data.action in {"menu_prices", "collected_prices", "price_cat", "price_step"}:
        from app.services.catalog_service import resolve_catalog_token
        from app.services.price_service import send_collected_prices

        step = data.path
        if data.action == "price_step" and not step:
            step = await resolve_catalog_token(session, telegram_id, data.arg)
            if not step:
                await telegram.send_message(chat_id, render_template("button_stale"))
                return "ok"
        await send_collected_prices(
            session,
            telegram,
            chat_id,
            namespace="emp",
            message_id=message_id,
            category_arg=data.arg if data.action == "price_cat" else None,
            page=data.page if data.action in {"price_cat", "price_step"} else 0,
            path=step if data.action == "price_step" else None,
            actor_telegram_id=telegram_id,
        )
        return "ok"

    if data.action in {"req_root", "req_cat", "req_step", "req_leaf", "req_manual"}:
        await _handle_request_catalog(
            session,
            employee_id=employee.id,
            telegram_id=telegram_id,
            chat_id=chat_id,
            message_id=message_id,
            data=data,
            telegram=telegram,
        )
        return "ok"

    if data.action == "pick_group":
        group = await session.get(ClientGroup, data.arg)
        if group is None or not group.active:
            await telegram.send_message(chat_id, render_template("employee_no_client_group"))
            return "ok"
        await _open_request_constructor(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            group_chat_id=int(group.chat_id),
            telegram=telegram,
        )
        return "ok"

    if data.action == "req_open":
        await _send_request_actions(
            session,
            request_id=data.arg,
            employee_id=employee.id,
            chat_id=chat_id,
            telegram=telegram,
            list_page=data.page,
            message_id=message_id,
        )
        return "ok"

    if data.action == "req_cancel":
        await _show(
            telegram,
            chat_id,
            render_template("cancel_confirm", request_id=data.arg),
            inline_keyboard(
                [
                    [_emp_button("Да, отменить", "req_cancel_yes", data.arg, data.page)],
                    [_emp_button("Нет", "req_open", data.arg, data.page)],
                ]
            ),
            message_id,
        )
        return "ok"

    if data.action == "req_cancel_yes":
        from app.services.deal_service import cancel_request

        await cancel_request(session, request_id=data.arg)
        await _show(
            telegram,
            chat_id,
            render_template("cancel_ok", request_id=data.arg),
            inline_keyboard([[_emp_button("К списку", "menu_requests")]]),
            message_id,
        )
        return "ok"

    if data.action == "req_recheck":
        await run_request_recheck(
            session, request_id=data.arg, chat_id=chat_id, telegram=telegram
        )
        return "ok"

    if data.action == "req_bargain" and not get_settings().supplier_rfq_enabled:
        await telegram.send_message(chat_id, render_template("rfq_disabled"))
        return "ok"

    if data.action == "req_deal" and not get_settings().supplier_rfq_enabled:
        request = await session.get(Request, data.arg)
        if request is None:
            await telegram.send_message(
                chat_id, render_template("request_not_found", request_id=data.arg)
            )
            return "ok"
        await show_deal_choices(
            session,
            telegram,
            chat_id,
            request,
            namespace="emp",
            message_id=message_id,
        )
        return "ok"

    if data.action == "deal_ok":
        await _close_deal_from_selection(
            session,
            request_id=data.arg,
            employee_id=employee.id,
            chat_id=chat_id,
            telegram=telegram,
            message_id=message_id,
            list_page=data.page,
        )
        return "ok"

    if data.action == "deal_custom":
        await begin_price_dialog(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            request_id=data.arg,
            kind="req_deal",
            employee_id=employee.id,
            telegram=telegram,
        )
        return "ok"

    if data.action == "req_bargain":
        await begin_price_dialog(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            request_id=data.arg,
            kind="req_bargain",
            employee_id=employee.id,
            telegram=telegram,
        )
        return "ok"

    if data.action == "req_parser":
        from app.services.first_price_publication_service import publish_parser_price_safe

        request = await session.get(Request, data.arg)
        if request is None:
            await telegram.send_message(
                chat_id, render_template("request_not_found", request_id=data.arg)
            )
            return "ok"
        outcome, cheaper_note = await publish_parser_price_safe(session, request)
        template = {
            "sent": "parser_price_sent",
            "already": "parser_price_already",
            "closed": "request_not_open",
        }.get(outcome, "parser_price_missing")
        notice = render_template(template, request_id=request.id)
        if cheaper_note:
            notice = f"{notice}\n{cheaper_note}"
        await _send_request_actions(
            session,
            request_id=request.id,
            employee_id=employee.id,
            chat_id=chat_id,
            telegram=telegram,
            message_id=message_id,
            notice=notice,
        )
        return "ok"

    if data.action == "req_lookup":
        from app.parsers.canonical_sku import price_list_sku_key_from_normalized
        from app.services.first_price_publication_service import (
            publish_price_list_price_safe,
        )
        from app.services.parser_diagnostics import record_lookup_misses
        from app.services.price_service import lookup_approved_price_list

        request = await session.get(Request, data.arg)
        if request is None:
            await telegram.send_message(
                chat_id, render_template("request_not_found", request_id=data.arg)
            )
            return "ok"
        published = await publish_price_list_price_safe(session, request)
        if published or request.price_state == RequestPriceState.published:
            await _send_request_actions(
                session,
                request_id=request.id,
                employee_id=employee.id,
                chat_id=chat_id,
                telegram=telegram,
                message_id=message_id,
                notice=render_template("price_lookup_done", request_id=request.id),
            )
            return "ok"
        lookup = await lookup_approved_price_list(
            session,
            canonical_sku_key=request.canonical_sku_key or "",
            price_list_sku_key=price_list_sku_key_from_normalized(request.normalized_json),
        )
        if lookup.reason is None:
            await _send_request_actions(
                session,
                request_id=request.id,
                employee_id=employee.id,
                chat_id=chat_id,
                telegram=telegram,
                message_id=message_id,
                notice=render_template("price_lookup_done", request_id=request.id),
            )
            return "ok"
        reason = lookup.reason
        await record_lookup_misses(session, telegram, [(request, reason)])
        await telegram.send_message(
            chat_id,
            render_template(
                "price_lookup_again",
                request_id=request.id,
                reason_text=reason.plain(),
            ),
        )
        return "ok"

    return "ignored"


async def _send_employee_menu(
    telegram: TelegramClientProtocol,
    chat_id: int,
    *,
    message_id: int | None = None,
) -> None:
    rows = [
        [_emp_button(EMP_NEW_REQUEST, "menu_new")],
        [_emp_button(EMP_MY_REQUESTS, "menu_requests")],
        [_emp_button(EMP_COLLECTED_PRICES, "menu_prices")],
    ]
    if get_settings().supplier_rfq_enabled:
        rows.append([_emp_button(EMP_PENDING_REPLIES, "menu_pending")])
    await _show(telegram, chat_id, "Меню", inline_keyboard(rows), message_id)


async def _begin_new_request(
    session: AsyncSession,
    *,
    telegram_id: int,
    chat_id: int,
    is_private_chat: bool,
    telegram: TelegramClientProtocol,
) -> None:
    if not is_private_chat:
        await _open_request_constructor(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            group_chat_id=chat_id,
            telegram=telegram,
        )
        return

    groups = [
        group
        for group in await admin_service.list_client_groups(session)
        if group.active
    ]
    if not groups:
        await telegram.send_message(chat_id, render_template("employee_no_client_group"))
        return
    if len(groups) == 1:
        await _open_request_constructor(
            session,
            telegram_id=telegram_id,
            chat_id=chat_id,
            group_chat_id=int(groups[0].chat_id),
            telegram=telegram,
        )
        return
    rows = [
        [_emp_button(group.title or str(group.chat_id), "pick_group", group.id)]
        for group in groups[:8]
    ]
    rows.append(cancel_row("emp"))
    await telegram.send_message(
        chat_id,
        render_template("employee_ask_pick_group"),
        reply_markup=inline_keyboard(rows),
    )


async def _open_request_constructor(
    session: AsyncSession,
    *,
    telegram_id: int,
    chat_id: int,
    group_chat_id: int,
    telegram: TelegramClientProtocol,
    message_id: int | None = None,
) -> None:
    await admin_service.set_dialog(
        session,
        telegram_id=telegram_id,
        state="catalog_request",
        payload={"group_chat_id": group_chat_id},
    )
    await _render_request_tree(
        session,
        telegram_id=telegram_id,
        chat_id=chat_id,
        group_chat_id=group_chat_id,
        telegram=telegram,
        message_id=message_id,
    )


async def _render_request_tree(
    session: AsyncSession,
    *,
    telegram_id: int,
    chat_id: int,
    group_chat_id: int,
    telegram: TelegramClientProtocol,
    message_id: int | None = None,
    path: str | None = None,
    page: int = 0,
) -> None:
    from app.services.catalog_service import load_screen

    screen = await load_screen(
        session,
        mode="request",
        namespace="emp",
        path=path,
        page=page,
        actor_telegram_id=telegram_id,
        group_chat_id=group_chat_id,
    )
    if screen.submit_id is not None:
        await _submit_catalog_request(
            session,
            item_id=screen.submit_id,
            employee_id=await _employee_id(session, telegram_id),
            telegram_id=telegram_id,
            chat_id=chat_id,
            telegram=telegram,
        )
        return
    await _show(telegram, chat_id, screen.text, screen.markup, message_id)


async def _employee_id(session: AsyncSession, telegram_id: int) -> int:
    from app.utils.whitelist import get_employee_by_telegram_id

    employee = await get_employee_by_telegram_id(session, telegram_id, require_active=True)
    return int(employee.id) if employee is not None else 0


async def _handle_request_catalog(
    session: AsyncSession,
    *,
    employee_id: int,
    telegram_id: int,
    chat_id: int,
    message_id: int | None,
    data: CallbackData,
    telegram: TelegramClientProtocol,
) -> None:
    from app.services.catalog_service import resolve_catalog_token
    from app.services.markup_service import MARKUP_CATEGORIES

    dialog = await admin_service.get_dialog(session, telegram_id)
    group_chat_id = int((dialog.payload or {}).get("group_chat_id") or 0) if dialog else 0
    if group_chat_id == 0 and chat_id < 0:
        group_chat_id = chat_id
    if data.action == "req_manual":
        await admin_service.set_dialog(
            session,
            telegram_id=telegram_id,
            state=_AWAIT_ASK,
            payload={"group_chat_id": group_chat_id},
        )
        await telegram.send_message(
            chat_id, render_template("employee_ask_prompt"), reply_markup=_prompt_markup()
        )
        return
    if data.action == "req_leaf":
        await _submit_catalog_request(
            session,
            item_id=data.arg,
            employee_id=employee_id,
            telegram_id=telegram_id,
            chat_id=chat_id,
            telegram=telegram,
        )
        return
    path: str | None = None
    if data.action == "req_cat":
        path = next((code for arg, _label, code in MARKUP_CATEGORIES if arg == data.arg), None)
    elif data.action == "req_step":
        path = data.path or await resolve_catalog_token(session, telegram_id, data.arg)
        if not path:
            await telegram.send_message(chat_id, render_template("button_stale"))
            return
    await _render_request_tree(
        session,
        telegram_id=telegram_id,
        chat_id=chat_id,
        group_chat_id=group_chat_id,
        telegram=telegram,
        message_id=message_id,
        path=path,
        page=data.page,
    )


async def _submit_catalog_request(
    session: AsyncSession,
    *,
    item_id: int,
    employee_id: int,
    telegram_id: int,
    chat_id: int,
    telegram: TelegramClientProtocol,
) -> None:
    from app.db.models import PriceListDraft, PriceListItem
    from app.services.catalog_service import rows_of, source_text_for

    item = await session.get(PriceListItem, item_id)
    if item is None or employee_id == 0:
        await telegram.send_message(chat_id, "Позиция не найдена. Откройте «Новый запрос» ещё раз.")
        return
    draft = await session.get(PriceListDraft, item.draft_id)
    if draft is None or draft.status not in {"approved", "approved_partial", "approved_queued"}:
        await telegram.send_message(chat_id, "Прайс обновился. Откройте «Новый запрос» ещё раз.")
        return
    dialog = await admin_service.get_dialog(session, telegram_id)
    group_chat_id = int((dialog.payload or {}).get("group_chat_id") or 0) if dialog else 0
    if group_chat_id == 0 and chat_id < 0:
        group_chat_id = chat_id
    if group_chat_id == 0:
        await telegram.send_message(chat_id, render_template("employee_no_client_group"))
        return
    row = rows_of([item])[0]
    await create_request(
        session,
        group_chat_id=group_chat_id,
        employee_id=employee_id,
        source_text=source_text_for(row),
        telegram=telegram,
        reply_chat_id=chat_id,
        price_list_sku_key=row.sku_key or None,
    )
    await admin_service.clear_dialog(session, telegram_id)


async def _send_my_requests(
    session: AsyncSession,
    *,
    employee_id: int,
    chat_id: int,
    telegram: TelegramClientProtocol,
    page: int = 0,
    message_id: int | None = None,
) -> None:
    requests = await list_open_requests_for_employee(
        session, employee_id=employee_id, limit=200
    )
    if not requests:
        await _show(
            telegram,
            chat_id,
            render_template("employee_requests_empty"),
            inline_keyboard([[_emp_button("В меню", "menu_home")]]),
            message_id,
        )
        return
    items = [
        (
            f"#{item.id} {(item.source_text or '')[:32]}",
            CallbackData(namespace="emp", action="req_open", arg=item.id, page=page),
        )
        for item in requests
    ]
    rows = paginated_keyboard(
        items,
        page=page,
        page_size=_PAGE_SIZE,
        nav_callback=CallbackData(namespace="emp", action="menu_requests"),
    )
    rows.append([_emp_button("В меню", "menu_home")])
    await _show(
        telegram,
        chat_id,
        render_template("employee_requests_list"),
        inline_keyboard(rows),
        message_id,
    )


async def _send_request_actions(
    session: AsyncSession,
    *,
    request_id: int,
    employee_id: int,
    chat_id: int,
    telegram: TelegramClientProtocol,
    list_page: int = 0,
    message_id: int | None = None,
    notice: str | None = None,
) -> None:
    request = await load_request_for_employee(
        session,
        request_id=request_id,
        employee_id=employee_id,
        chat_id=chat_id,
        is_private_chat=True,
    )
    if request is None:
        await telegram.send_message(
            chat_id, render_template("request_not_found", request_id=request_id)
        )
        return
    text = await render_admin_request_detail(
        session,
        request,
        status_label=request.status.value,
    )
    if notice:
        text = f"{notice}\n\n{text}"
    if get_settings().supplier_rfq_enabled:
        rows = [
            [_emp_button("Перепроверка", "req_recheck", request.id, list_page)],
            [_emp_button("Торг", "req_bargain", request.id, list_page)],
            [_emp_button("Сделка", "req_deal", request.id, list_page)],
            [_emp_button("Отменить заявку", "req_cancel", request.id, list_page)],
        ]
    else:
        rows = [
            [_emp_button("Проверить парсер", "req_parser", request.id, list_page)],
            [
                _emp_button("Найти цену в прайсе", "req_lookup", request.id, list_page),
                _emp_button("Сделка", "req_deal", request.id, list_page),
            ],
            [_emp_button("Отменить заявку", "req_cancel", request.id, list_page)],
        ]
    rows.append(
        [
            _emp_button("◀ Назад", "menu_requests", page=list_page),
            _emp_button("В меню", "menu_home"),
        ]
    )
    await _show(telegram, chat_id, text, inline_keyboard(rows), message_id)


def _parse_supplier_and_price(text: str) -> tuple[int | None, Decimal | None]:
    parts = text.replace(",", ".").split()
    if len(parts) == 1:
        try:
            return None, Decimal(parts[0])
        except Exception:
            return None, None
    if len(parts) >= 2 and parts[0].isdigit():
        try:
            return int(parts[0]), Decimal(parts[1])
        except Exception:
            return None, None
    return None, None


async def published_purchase_price(session: AsyncSession, request_id: int) -> Decimal | None:
    from sqlalchemy import select

    from app.db.models import RequestPriceSelection

    selection = await session.scalar(
        select(RequestPriceSelection)
        .where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == "published",
        )
        .order_by(RequestPriceSelection.id.desc())
        .limit(1)
    )
    if selection is None:
        return None
    return selection.purchase_unit_price


async def show_deal_choices(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    request: Request,
    *,
    namespace: str,
    message_id: int | None,
) -> None:
    price = await published_purchase_price(session, request.id)
    if price is None:
        await _show(
            telegram,
            chat_id,
            render_template("deal_no_price_source", request_id=request.id),
            inline_keyboard([cancel_row(namespace)]),
            message_id,
        )
        return
    rows = [
        [
            button(
                f"Зафиксировать по {price} ₽",
                cd=CallbackData(namespace=namespace, action="deal_ok", arg=request.id),
            )
        ],
        [
            button(
                "Другая цена",
                cd=CallbackData(namespace=namespace, action="deal_custom", arg=request.id),
            )
        ],
        cancel_row(namespace),
    ]
    await _show(
        telegram,
        chat_id,
        render_template("deal_confirm_prompt", request_id=request.id, price=price),
        inline_keyboard(rows),
        message_id,
    )


async def begin_price_dialog(
    session: AsyncSession,
    *,
    telegram_id: int,
    chat_id: int,
    request_id: int,
    kind: str,
    employee_id: int,
    telegram: TelegramClientProtocol,
) -> None:
    await admin_service.set_dialog(
        session,
        telegram_id=telegram_id,
        state=_AWAIT_PRICE,
        payload={"request_id": request_id, "kind": kind, "employee_id": employee_id},
    )
    await telegram.send_message(
        chat_id,
        render_template("employee_price_prompt", request_id=request_id),
        reply_markup=_prompt_markup(),
    )


async def run_request_recheck(
    session: AsyncSession,
    *,
    request_id: int,
    chat_id: int,
    telegram: TelegramClientProtocol,
) -> None:
    if not get_settings().supplier_rfq_enabled:
        await telegram.send_message(chat_id, render_template("rfq_disabled"))
        return
    updated = await schedule_recheck(
        session, request_id=request_id, hours=RECHECK_HOURS_DEFAULT
    )
    due_at = updated.recheck_at.isoformat() if updated.recheck_at else "—"
    await telegram.send_message(
        chat_id,
        render_template(
            "recheck_scheduled",
            request_id=request_id,
            hours=RECHECK_HOURS_DEFAULT,
            due_at=due_at,
        ),
    )


async def _close_deal_from_selection(
    session: AsyncSession,
    *,
    request_id: int,
    employee_id: int,
    chat_id: int,
    telegram: TelegramClientProtocol,
    message_id: int | None,
    list_page: int,
) -> None:
    from app.services.deal_service import (
        DealAlreadyExistsError,
        DealNoPriceSourceError,
        RequestNotOpenError,
        create_deal_from_selection,
    )

    try:
        await create_deal_from_selection(session, request_id=request_id)
    except DealNoPriceSourceError:
        await telegram.send_message(
            chat_id, render_template("deal_no_price_source", request_id=request_id)
        )
        return
    except DealAlreadyExistsError:
        notice = render_template("deal_already_exists", request_id=request_id)
    except RequestNotOpenError:
        notice = render_template("request_not_open", request_id=request_id)
    else:
        notice = "Сделка зафиксирована"
    await _send_request_actions(
        session,
        request_id=request_id,
        employee_id=employee_id,
        chat_id=chat_id,
        telegram=telegram,
        list_page=list_page,
        message_id=message_id,
        notice=notice,
    )


async def _apply_price_text(
    session: AsyncSession,
    *,
    text: str,
    payload: dict,
    chat_id: int,
    employee_id: int,
    is_private_chat: bool,
    telegram: TelegramClientProtocol,
) -> bool:
    request_id = int(payload.get("request_id") or 0)
    kind = str(payload.get("kind") or "")
    supplier_id, price = _parse_supplier_and_price(text)
    if price is None:
        await telegram.send_message(
            chat_id,
            render_template("employee_price_prompt", request_id=request_id),
            reply_markup=_prompt_markup(),
        )
        return False
    request = await load_request_for_employee(
        session,
        request_id=request_id,
        employee_id=employee_id,
        chat_id=chat_id,
        is_private_chat=is_private_chat,
    )
    if request is None:
        await telegram.send_message(chat_id, render_template("request_not_found", request_id=request_id))
        return True
    if kind == "req_deal" and supplier_id is None:
        from app.services.deal_service import (
            DealAlreadyExistsError,
            DealNoPriceSourceError,
            RequestNotOpenError,
            create_deal_from_selection,
        )

        try:
            deal = await create_deal_from_selection(
                session, request_id=request_id, final_price=price
            )
        except DealNoPriceSourceError:
            await telegram.send_message(
                chat_id, render_template("deal_no_price_source", request_id=request_id)
            )
            return True
        except DealAlreadyExistsError:
            await telegram.send_message(
                chat_id, render_template("deal_already_exists", request_id=request_id)
            )
            return True
        except RequestNotOpenError:
            await telegram.send_message(
                chat_id, render_template("request_not_open", request_id=request_id)
            )
            return True
        await telegram.send_message(
            chat_id,
            render_template(
                "deal_closed",
                request_id=request_id,
                supplier_id=deal.chosen_supplier_id,
                final_price=price,
            ),
        )
        return True
    if supplier_id is None:
        supplier_id = await resolve_manual_price_supplier(session, request_id=request_id)
        if supplier_id is None:
            await telegram.send_message(
                chat_id,
                render_template("employee_price_prompt", request_id=request_id),
                reply_markup=_prompt_markup(),
            )
            return False
    if kind == "req_deal":
        try:
            deal = await create_deal(
                session,
                request_id=request_id,
                supplier_id=supplier_id,
                final_price=price,
            )
        except SupplierNotFoundError:
            await telegram.send_message(
                chat_id,
                render_template("supplier_not_found", supplier_id=supplier_id),
            )
            return True
        await telegram.send_message(
            chat_id,
            render_template(
                "deal_closed",
                request_id=request_id,
                supplier_label=format_supplier_label(
                    None, deal.chosen_supplier_id or supplier_id
                ),
                final_price=price,
            ),
        )
        return True
    await start_bargain(
        session,
        request_id=request_id,
        target_price=price,
        telegram=telegram,
        supplier_id=supplier_id,
    )
    await telegram.send_message(
        chat_id,
        render_template(
            "bargain_sent",
            request_id=request_id,
            target_price=price,
            supplier_label=format_supplier_label(None, supplier_id),
        ),
    )
    return True
