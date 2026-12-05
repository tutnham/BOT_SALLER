"""Telegram webhook dispatcher (TECH DOC §7.1)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from loguru import logger
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.session import get_db
from app.handlers.admin_menu import handle_admin_callback, handle_admin_message
from app.handlers.business_events import (
    handle_business_connection,
    handle_business_message,
    handle_deleted_business_messages,
    handle_edited_business_message,
)
from app.handlers.chat_events import handle_my_chat_member
from app.handlers.employee_commands import handle_employee_message
from app.handlers.employee_home import employee_waiting_text, handle_employee_callback
from app.handlers.llm_billing_commands import handle_set_llm_price
from app.handlers.owner_commands import handle_owner_message
from app.handlers.price_approval import handle_price_callback, handle_price_command
from app.handlers.start_handler import handle_start, is_start_command
from app.handlers.supplier_messages import handle_reply
from app.services import admin_service
from app.services.alert_service import send_admin_alert
from app.services.client_transcript_service import record_client_group_message
from app.services.price_service import is_price_command_chat
from app.services.routing_service import chat_role
from app.telegram.client import (
    TelegramClientProtocol,
    get_telegram_client,
    public_client_send_active,
    push_telegram_client,
    reset_telegram_client,
)
from app.telegram.deps import verify_telegram_secret_token
from app.telegram.home_buttons import (
    EMPLOYEE_BUTTONS,
    HELP_BUTTON,
    OWNER_BUTTONS,
    OWNER_MENU,
    OWNER_REQUESTS,
)
from app.telegram.keyboards import CallbackData
from app.templates.messages_ru import render_template
from app.utils.idempotency import is_duplicate_update, mark_update_processed
from app.utils.telegram import extract_message_text
from app.utils.whitelist import (
    is_employee,
    is_owner,
    is_supplier,
    resolve_price_approver,
)

_PRICE_COMMAND_PREFIXES = ("/approve_price", "/reject_price")
_OWNER_TYPED_SLASH = ("/markup", "/supplier_cat", "/bind")


class _StaffOnlyGroupClient:
    """In a client group, bot replies go only to the employee who asked."""

    def __init__(
        self,
        inner: TelegramClientProtocol,
        *,
        group_chat_id: int,
        receiver_user_id: int,
    ) -> None:
        self._inner = inner
        self._group_chat_id = int(group_chat_id)
        self._receiver_user_id = int(receiver_user_id)

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int:
        if (
            not public_client_send_active()
            and int(chat_id) == self._group_chat_id
            and kwargs.get("ephemeral_message_parameters") is None
        ):
            kwargs["ephemeral_message_parameters"] = {
                "receiver_user_id": self._receiver_user_id,
            }
        return await self._inner.send_message(chat_id, text, **kwargs)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        **kwargs: Any,
    ) -> None:
        if int(chat_id) != self._group_chat_id or public_client_send_active():
            await self._inner.edit_message_text(chat_id, message_id, text, **kwargs)
            return
        await _delete_chat_message(self._inner, int(chat_id), int(message_id))
        await self.send_message(
            chat_id,
            text,
            parse_mode=kwargs.get("parse_mode"),
            reply_markup=kwargs.get("reply_markup"),
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


async def _delete_chat_message(
    telegram: TelegramClientProtocol,
    chat_id: int,
    message_id: int,
) -> None:
    try:
        await telegram.delete_message(chat_id, message_id)
    except Exception:
        logger.warning(
            "client group message delete failed chat_id={} message_id={}",
            chat_id,
            message_id,
        )


async def _run_client_group_staff(
    telegram: TelegramClientProtocol,
    *,
    chat_id: int,
    receiver_user_id: int,
    message: dict[str, Any],
    call: Any,
) -> str:
    proxy = _StaffOnlyGroupClient(
        telegram,
        group_chat_id=chat_id,
        receiver_user_id=receiver_user_id,
    )
    token = push_telegram_client(proxy)
    try:
        status = await call(proxy)
    finally:
        reset_telegram_client(token)
    if status != "ignored":
        message_id = message.get("message_id")
        if message_id is not None:
            await _delete_chat_message(telegram, chat_id, int(message_id))
    return status


class _CallbackTracker:
    """Counts answerCallbackQuery so a missed handler still stops the spinner."""

    def __init__(self, inner: TelegramClientProtocol) -> None:
        self._inner = inner
        self.answered = False

    async def answer_callback_query(self, *args: Any, **kwargs: Any) -> None:
        self.answered = True
        await self._inner.answer_callback_query(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

router = APIRouter(prefix="/telegram", tags=["telegram"])
_GROUP_TYPES = frozenset({"group", "supergroup"})


class TelegramWebhookUpdate(BaseModel):
    """Validated webhook envelope. Unknown fields preserved for handlers."""

    model_config = ConfigDict(extra="allow")
    update_id: int | None = None
    message: dict[str, Any] | None = None
    edited_message: dict[str, Any] | None = None
    callback_query: dict[str, Any] | None = None
    my_chat_member: dict[str, Any] | None = None
    business_connection: dict[str, Any] | None = None
    business_message: dict[str, Any] | None = None
    edited_business_message: dict[str, Any] | None = None
    deleted_business_messages: dict[str, Any] | None = None


def _get_message(update: dict[str, Any]) -> dict[str, Any] | None:
    """Edits are transcribed separately, never redispatched as commands."""
    return update.get("message")


def _message_text(message: dict[str, Any]) -> str:
    text = extract_message_text(message)
    max_len = get_settings().max_message_text_len
    if len(text) > max_len:
        return text[:max_len]
    return text


def _is_reply_to_bot(message: dict[str, Any]) -> bool:
    reply = message.get("reply_to_message") or {}
    from_user = reply.get("from") or {}
    return bool(from_user.get("is_bot"))


def _mentions_bot(message: dict[str, Any]) -> bool:
    """True when message @mentions configured bot username."""
    username = (get_settings().telegram_bot_username or "").lstrip("@").lower()
    if not username:
        return False

    text = _message_text(message)
    if f"@{username}" in text.lower():
        return True

    entities = message.get("entities") or message.get("caption_entities") or []
    for entity in entities:
        if entity.get("type") != "mention":
            continue
        offset = int(entity.get("offset", 0))
        length = int(entity.get("length", 0))
        mention = text[offset : offset + length].lstrip("@").lower()
        if mention == username:
            return True
    return False


async def _record_group_transcript(session: AsyncSession, **kwargs: Any) -> None:
    """Keep a missing transcript table from aborting the command transaction."""
    nested = await session.begin_nested()
    try:
        await record_client_group_message(session, **kwargs)
        # The insert catches its own error and leaves Postgres aborted.
        await session.execute(text("SELECT 1"))
        await nested.commit()
    except Exception:
        await nested.rollback()
        logger.warning(
            "client transcript inbound failed chat_id={}", kwargs.get("chat_id")
        )


def _is_nl_gated_group_message(message: dict[str, Any]) -> bool:
    """Privacy-Mode-safe gate for NL synonyms: reply-to-bot or @mention."""
    text = _message_text(message)
    if not text or text.startswith("/"):
        return False
    return _is_reply_to_bot(message) or _mentions_bot(message)


async def _route_message(
    session: AsyncSession,
    message: dict[str, Any],
) -> str:
    chat = message.get("chat") or {}
    chat_type = chat.get("chat_type") or chat.get("type")
    text = _message_text(message)
    # Capture before every dispatch gate, including commands, mentions, replies,
    # waiting-state input and anonymous/media posts. The service checks scope
    # inside a savepoint, so an optional transcript failure cannot poison dispatch.
    if chat_type in _GROUP_TYPES and chat.get("id") is not None:
        await _record_group_transcript(
            session, chat_id=int(chat["id"]), message=message, text=text,
        )
    from_user = message.get("from") or {}
    from_id = from_user.get("id")
    if from_id is None:
        return "ignored"

    telegram = get_telegram_client()

    if chat_type in _GROUP_TYPES:
        chat_id = chat.get("id")
        if chat_id is None:
            return "ignored"
        if text.startswith(_PRICE_COMMAND_PREFIXES):
            role = await chat_role(session, int(chat_id))
            if role == "client_group" or await is_price_command_chat(
                session, int(chat_id)
            ):
                approver = await resolve_price_approver(session, int(from_id))
                if approver is not None:
                    if role == "client_group":
                        return await _run_client_group_staff(
                            telegram,
                            chat_id=int(chat_id),
                            receiver_user_id=int(from_id),
                            message=message,
                            call=lambda proxy: handle_price_command(
                                session,
                                message,
                                approver=approver,
                                telegram=proxy,
                            ),
                        )
                    return await handle_price_command(
                        session,
                        message,
                        approver=approver,
                        telegram=telegram,
                    )
            return "ignored"
        role = await chat_role(session, int(chat_id))
        if role == "client_group":
            waiting = await employee_waiting_text(session, int(from_id))
            if (
                text.startswith("/")
                or _is_nl_gated_group_message(message)
                or text in EMPLOYEE_BUTTONS
                or waiting
            ):
                return await _run_client_group_staff(
                    telegram,
                    chat_id=int(chat_id),
                    receiver_user_id=int(from_id),
                    message=message,
                    call=lambda proxy: handle_employee_message(
                        session, message, telegram=proxy
                    ),
                )
            return "ignored"
        if role == "supplier_chat":
            if not get_settings().supplier_rfq_enabled:
                return "ignored"
            return await handle_reply(session, message, telegram=telegram)
        # Unknown group: allow owner to bind it via pending flow, otherwise ignore.
        if await is_owner(session, int(from_id)) and text.startswith("/"):
            return await handle_admin_message(session, message, telegram=telegram)
        return "ignored"

    if chat_type == "private":
        if is_start_command(message):
            return await handle_start(session, message, telegram=telegram)

        if await is_supplier(session, int(from_id)):
            if not get_settings().supplier_rfq_enabled:
                return "ignored"
            return await handle_reply(session, message, telegram=telegram)

        if text.startswith(_PRICE_COMMAND_PREFIXES):
            approver = await resolve_price_approver(session, int(from_id))
            if approver is not None:
                return await handle_price_command(
                    session,
                    message,
                    approver=approver,
                    telegram=telegram,
                )

        if await is_owner(session, int(from_id)):
            if text in OWNER_BUTTONS and not text.startswith("/"):
                await admin_service.clear_dialog(session, int(from_id))
                if text == OWNER_MENU:
                    return await handle_admin_message(session, message, telegram=telegram)
                from app.handlers.owner_commands import (
                    send_markup_list,
                    send_owner_report,
                )
                from app.telegram.home_buttons import (
                    OWNER_MARKUP,
                    OWNER_PURCHASE_REPORT,
                    OWNER_REPORT_DAY,
                    OWNER_REPORT_WEEK,
                )

                if text == OWNER_REPORT_DAY:
                    await send_owner_report(
                        session, chat_id=int(chat["id"]), period="day", telegram=telegram
                    )
                    return "ok"
                if text == OWNER_REPORT_WEEK:
                    await send_owner_report(
                        session, chat_id=int(chat["id"]), period="week", telegram=telegram
                    )
                    return "ok"
                if text == OWNER_PURCHASE_REPORT:
                    from app.handlers.purchase_report_commands import (
                        handle_purchase_report_command,
                    )

                    await handle_purchase_report_command(
                        session,
                        text="/purchase_report today",
                        chat_id=int(chat["id"]),
                        telegram_id=int(from_id),
                        telegram=telegram,
                    )
                    return "ok"
                if text == OWNER_MARKUP:
                    await send_markup_list(
                        session, chat_id=int(chat["id"]), telegram=telegram
                    )
                    return "ok"
                if text == OWNER_REQUESTS:
                    from app.handlers.admin_menu import _send_request_list

                    await _send_request_list(
                        session, telegram, int(chat["id"]), 0
                    )
                    return "ok"
                if text == HELP_BUTTON:
                    help_key = (
                        "help_rfq_off"
                        if not get_settings().supplier_rfq_enabled
                        else "help"
                    )
                    await telegram.send_message(
                        int(chat["id"]), render_template(help_key)
                    )
                    return "ok"
            if text.startswith("/menu") or text.startswith("/admin") or text.startswith("/help"):
                await admin_service.clear_dialog(session, int(from_id))
            if text.startswith("/menu") or text.startswith("/admin"):
                return await handle_admin_message(session, message, telegram=telegram)
            if text.startswith("/help"):
                help_key = (
                    "help_rfq_off"
                    if not get_settings().supplier_rfq_enabled
                    else "help"
                )
                await telegram.send_message(int(chat["id"]), render_template(help_key))
                return "ok"
            if text.startswith("/set_llm_price"):
                return await handle_set_llm_price(session, message, telegram=telegram)
            if text.startswith("/purge_request") or text.startswith("/purge_old"):
                return await handle_owner_message(session, message, telegram=telegram)
            if text.startswith("/report") or text.startswith("/stats"):
                return await handle_owner_message(session, message, telegram=telegram)
            if text.startswith("/"):
                if not text.startswith(_OWNER_TYPED_SLASH):
                    await admin_service.clear_dialog(session, int(from_id))
                    await telegram.send_message(
                        int(chat["id"]), render_template("unknown_command")
                    )
                return await handle_admin_message(session, message, telegram=telegram)
            if await admin_service.get_dialog(session, int(from_id)) is not None:
                return await handle_admin_message(session, message, telegram=telegram)

        if await is_employee(session, int(from_id)):
            return await handle_employee_message(session, message, telegram=telegram)

    return "ignored"


async def _route_callback(
    session: AsyncSession,
    callback_query: dict[str, Any],
) -> str:
    raw = get_telegram_client()
    client: TelegramClientProtocol = raw
    callback_message = callback_query.get("message") or {}
    callback_chat = callback_message.get("chat") or {}
    callback_type = callback_chat.get("chat_type") or callback_chat.get("type")
    callback_chat_id = callback_chat.get("id")
    callback_from = (callback_query.get("from") or {}).get("id")
    if (
        callback_type in _GROUP_TYPES
        and callback_chat_id is not None
        and callback_from is not None
        and await chat_role(session, int(callback_chat_id)) == "client_group"
    ):
        client = _StaffOnlyGroupClient(
            raw,
            group_chat_id=int(callback_chat_id),
            receiver_user_id=int(callback_from),
        )
    tracker = _CallbackTracker(client)
    token = push_telegram_client(tracker)
    try:
        return await _dispatch_callback(session, callback_query)
    finally:
        reset_telegram_client(token)
        if not tracker.answered:
            callback_id = str(callback_query.get("id") or "")
            if callback_id:
                try:
                    await raw.answer_callback_query(callback_id)
                except Exception:
                    logger.warning("callback answer failed id={}", callback_id)


async def _dispatch_callback(
    session: AsyncSession,
    callback_query: dict[str, Any],
) -> str:
    telegram = get_telegram_client()
    from_user = callback_query.get("from") or {}
    from_id = from_user.get("id")
    if from_id is None:
        return "ignored"

    cd = CallbackData.decode(callback_query.get("data"))
    callback_id = callback_query.get("id", "")
    if cd is None:
        if callback_id:
            await telegram.answer_callback_query(
                callback_id, text=render_template("button_stale")
            )
        return "ignored"

    if cd.namespace == "admin":
        if not await is_owner(session, int(from_id)):
            await telegram.answer_callback_query(
                callback_id, text=render_template("access_denied")
            )
            return "ignored"
        return await handle_admin_callback(session, callback_query)

    if cd.namespace == "emp":
        return await handle_employee_callback(
            session, callback_query, telegram=telegram
        )

    if cd.namespace == "inbox":
        from app.handlers.employee_inbox import handle_inbox_callback

        return await handle_inbox_callback(
            session, callback_query, telegram=telegram
        )

    if cd.namespace == "batch":
        from app.handlers.batch_callbacks import handle_batch_callback

        return await handle_batch_callback(
            session, callback_query, telegram=telegram
        )

    if cd.namespace == "price":
        if await resolve_price_approver(session, int(from_id)) is None:
            await telegram.answer_callback_query(
                callback_id, text=render_template("access_denied")
            )
            return "ignored"
        return await handle_price_callback(session, callback_query)

    if cd.namespace == "sup":
        from app.config import get_settings

        if not get_settings().supplier_rfq_enabled:
            await telegram.answer_callback_query(
                callback_id, text=render_template("rfq_disabled")[:200]
            )
            return "ignored"
        from app.services.supplier_bind_session_service import (
            handle_supplier_bind_callback,
        )

        return await handle_supplier_bind_callback(
            session, callback_query=callback_query, telegram=telegram
        )

    if cd.namespace == "reprice":
        from app.handlers.reprice_callbacks import handle_reprice_callback

        return await handle_reprice_callback(
            session, callback_query, telegram=telegram
        )

    if cd.namespace == "chanprice":
        from app.handlers.channel_price_callbacks import handle_channel_price_callback

        return await handle_channel_price_callback(
            session, callback_query, telegram=telegram
        )

    if cd.namespace == "reqstatus":
        from app.handlers.request_status_callbacks import handle_request_status_callback

        return await handle_request_status_callback(
            session, callback_query, telegram=telegram
        )

    return "ignored"


async def _route_my_chat_member(
    session: AsyncSession,
    my_chat_member: dict[str, Any],
) -> str:
    return await handle_my_chat_member(session, my_chat_member)


async def _route_update(
    session: AsyncSession,
    update: dict[str, Any],
) -> str:
    if update.get("callback_query") is not None:
        return await _route_callback(session, update["callback_query"])
    if update.get("my_chat_member") is not None:
        return await _route_my_chat_member(session, update["my_chat_member"])
    if update.get("business_connection") is not None:
        return await handle_business_connection(session, update["business_connection"])
    if update.get("business_message") is not None:
        return await handle_business_message(
            session,
            update["business_message"],
            telegram=get_telegram_client(),
        )
    if update.get("edited_business_message") is not None:
        return await handle_edited_business_message(
            session,
            update["edited_business_message"],
            telegram=get_telegram_client(),
        )
    if update.get("deleted_business_messages") is not None:
        return await handle_deleted_business_messages(
            session,
            update["deleted_business_messages"],
            telegram=get_telegram_client(),
        )

    edited = update.get("edited_message")
    if edited is not None:
        chat = edited.get("chat") or {}
        if (chat.get("type") or chat.get("chat_type")) in _GROUP_TYPES and chat.get("id") is not None:
            await _record_group_transcript(
                session, chat_id=int(chat["id"]), message=edited,
                text=_message_text(edited), edited=True,
            )
        return "ignored"

    message = _get_message(update)
    if message is not None:
        return await _route_message(session, message)
    return "ignored"


@router.post("/webhook", dependencies=[Depends(verify_telegram_secret_token)])
async def telegram_webhook(
    update: TelegramWebhookUpdate,
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """
    Dispatch Telegram Update from Telegram webhook.

    Always returns HTTP 200 except when ``verify_telegram_secret_token`` rejects (401).
    """
    update_data = update.model_dump(mode="python")
    update_id = update.update_id
    if update_id is None:
        return {"status": "ignored"}

    from app.services.telemetry import record_webhook_accepted, record_webhook_error

    record_webhook_accepted()
    settings = get_settings()
    if settings.webhook_async_enabled:
        from app.services.inbox_service import enqueue_webhook_update

        try:
            status, _inbox_id = await enqueue_webhook_update(
                session,
                tg_update_id=int(update_id),
                payload=update_data,
            )
            await session.commit()
        except Exception:
            record_webhook_error()
            raise
        return {"status": status}

    if await is_duplicate_update(session, int(update_id)):
        return {"status": "duplicate"}

    if await mark_update_processed(session, int(update_id)):
        await session.commit()
        return {"status": "duplicate"}
    await session.commit()

    try:
        status = await _route_update(session, update_data)
        await session.commit()
        return {"status": status}
    except Exception as exc:
        record_webhook_error()
        await session.rollback()
        logger.exception(
            "Webhook processing failed update_id={} error_type={}",
            update_id,
            type(exc).__name__,
        )
        # Чат недоступен навсегда: повтор снова выполнит ту же команду.
        from app.services.outbox_service import _is_permanent_delivery_error

        if _is_permanent_delivery_error(str(exc)) or "record_direct_delivery" in str(exc):
            return {"status": "error"}
        # A2: не теряем обновление в sync-режиме — снимаем отметку и кладём
        # payload в webhook_inbox для повтора воркером/inline-циклом (далее DLQ).
        try:
            from app.services.inbox_service import enqueue_failed_sync_update
            from app.utils.idempotency import unmark_update_processed

            await unmark_update_processed(session, int(update_id))
            await enqueue_failed_sync_update(
                session,
                tg_update_id=int(update_id),
                payload=update_data,
                error_text=f"{type(exc).__name__}: {exc}",
            )
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception(
                "Failed to enqueue sync webhook failure update_id={}",
                update_id,
            )
        telegram = get_telegram_client()
        await send_admin_alert(
            f"⚠️ Backend webhook error\n"
            f"Error: {type(exc).__name__}\n"
            f"Update ID: {update_id if update_id is not None else 'n/a'}",
            telegram=telegram,
        )
        return {"status": "error"}
