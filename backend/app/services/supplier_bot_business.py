"""Business-канал бота поставщика: чтение диалога, без заказа и без handle_reply."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    BusinessConnection,
    Supplier,
    SupplierBotInbox,
)
from app.services.supplier_bot_ingest import ingest_bot_price
from app.telegram.client import TelegramClientProtocol
from app.utils.business_time import get_business_day_bounds

WINDOW = timedelta(hours=24)
FEED_NOTICE_KIND = "supplier_bot_feed"
PRICE_UPDATED_KIND = "supplier_bot_price_updated"
FEED_NOTICE_TEXT_LIMIT = 3500
_PRICE_UPDATED_TEMPLATES = {
    "approved": "price_approved",
    "approved_queued": "price_approved_queued",
}


def business_revision(message_id: int, when: str, text: str) -> str:
    raw = f"{message_id}|{when}|{text}".encode()
    return hashlib.sha256(raw).hexdigest()


def _message_text(message: dict[str, Any]) -> str:
    return str(message.get("text") or message.get("caption") or "")


def _message_moment(message: dict[str, Any]) -> datetime:
    raw = message.get("edit_date") or message.get("date")
    if isinstance(raw, int):
        return datetime.fromtimestamp(raw, UTC)
    return datetime.now(UTC)


async def _matched_supplier(
    session: AsyncSession,
    message: dict[str, Any],
) -> Supplier | None:
    if not get_settings().supplier_bot_business_channel_enabled:
        return None
    connection_id = message.get("business_connection_id")
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if connection_id is None or chat_id is None:
        return None
    from_id = (message.get("from") or {}).get("id")
    if from_id is not None and int(from_id) != int(chat_id):
        return None
    supplier = await session.scalar(
        select(Supplier).where(
            Supplier.bot_peer_id == int(chat_id),
            Supplier.bot_enabled.is_(True),
            Supplier.bot_source_key.is_not(None),
        )
    )
    if supplier is None:
        return None
    if supplier.bot_business_connection_id != str(connection_id):
        supplier.bot_business_connection_id = str(connection_id)
    return supplier


def _envelope(
    supplier: Supplier,
    message: dict[str, Any],
    *,
    revision: str,
) -> dict[str, Any]:
    settings = get_settings()
    moment = _message_moment(message)
    text = _message_text(message)
    start, end = get_business_day_bounds(moment, settings.tz)
    within = start <= moment < end
    edited = message.get("edit_date")
    edited_at = (
        datetime.fromtimestamp(int(edited), UTC).isoformat()
        if isinstance(edited, int)
        else None
    )
    return {
        "schema": "supplier_bot_feed.v1",
        "source_key": supplier.bot_source_key,
        "backend_supplier_id": supplier.id,
        "business_date": start.date().isoformat(),
        "business_tz": settings.tz,
        "source_revision": revision,
        "scenario_version": "business.v1",
        "scenario_hash": revision[:16],
        "parts": [
            {
                "index": 0,
                "message_id": int(message["message_id"]),
                "content_type": "text",
                "telegram_message_at": moment.isoformat(),
                "telegram_edited_at": edited_at,
                "text": text or None,
                "file": None,
            }
        ],
        "file_refs": [],
        "completeness": {
            "parts_seen": 1 if text.strip() else 0,
            "min_parts": 1,
            "end_marker_seen": True,
            "complete": bool(text.strip()),
        },
        "freshness": {
            "max_age_hours": 8,
            "oldest_part_at": moment.isoformat(),
            "within_business_day": within,
        },
        "collected_at": datetime.now(UTC).isoformat(),
    }


async def _feed_notice_chats(
    session: AsyncSession,
    supplier_id: int,
    *,
    actor_telegram_id: int | None,
) -> list[int]:
    """Куда уходит уведомление: владелец бизнес-канала, сотрудник заявки, операторы."""
    from app.db.models import Employee, Quote, Request, RequestStatus
    from app.services.alert_service import list_operator_destinations

    chats: list[int] = []
    if actor_telegram_id is not None:
        chats.append(int(actor_telegram_id))
    request = await session.scalar(
        select(Request)
        .join(Quote, Quote.request_id == Request.id)
        .where(Quote.supplier_id == supplier_id, Request.status == RequestStatus.open)
        .order_by(Request.id.desc())
        .limit(1)
    )
    if request is not None and request.employee_id is not None:
        employee = await session.get(Employee, int(request.employee_id))
        if employee is not None and employee.active and employee.telegram_id:
            chats.append(int(employee.telegram_id))
    chats.extend(int(value) for value in await list_operator_destinations(session))
    unique: list[int] = []
    for chat_id in chats:
        if chat_id not in unique:
            unique.append(chat_id)
    return unique


async def _queue_feed_notice(
    session: AsyncSession,
    *,
    supplier: Supplier,
    text: str,
    parsed: bool,
    revision: str,
    actor_telegram_id: int | None = None,
) -> None:
    """Уведомление в transactional outbox: переживает перезапуск и повтор вебхука.

    Ключ ``{kind}:{source}:{revision}:{chat}`` означает одно уведомление на новое
    сообщение; повторная доставка той же revision уже не проходит по unique.
    """
    from app.db.models import TelegramOutbox
    from app.templates.messages_ru import render_template

    body = text.strip()
    if len(body) > FEED_NOTICE_TEXT_LIMIT:
        body = body[:FEED_NOTICE_TEXT_LIMIT] + "…"
    note = render_template(
        "supplier_bot_feed_parsed" if parsed else "supplier_bot_feed_unparsed",
        source_label=supplier.bot_source_key or "бот",
        full_text=body,
    )
    source_key = str(supplier.bot_source_key or supplier.id)
    chats = await _feed_notice_chats(
        session, int(supplier.id), actor_telegram_id=actor_telegram_id
    )
    if not chats:
        logger.warning(
            "supplier bot notice without destination source_key={} revision={}",
            source_key,
            revision[:12],
        )
        return
    for chat_id in chats:
        await session.execute(
            insert(TelegramOutbox)
            .values(
                dedupe_key=f"{FEED_NOTICE_KIND}:{source_key}:{revision}:{chat_id}",
                chat_id=chat_id,
                supplier_id=supplier.id,
                text=note,
                kind=FEED_NOTICE_KIND,
                status="pending",
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
        )
    await session.flush()


async def _queue_price_updated_notice(
    session: AsyncSession,
    *,
    supplier: Supplier,
    draft: dict[str, Any],
    revision: str,
    actor_telegram_id: int | None,
) -> None:
    """После автоутверждения — в те же чаты, что и «разобраны в черновик»."""
    from app.db.models import TelegramOutbox
    from app.templates.messages_ru import render_template

    template = _PRICE_UPDATED_TEMPLATES.get(str(draft.get("approve_outcome") or ""))
    draft_id = draft.get("draft_id")
    if template is None or draft_id is None:
        return
    note = render_template(template, draft_id=int(draft_id))
    source_key = str(supplier.bot_source_key or supplier.id)
    chats = await _feed_notice_chats(
        session, int(supplier.id), actor_telegram_id=actor_telegram_id
    )
    for chat_id in chats:
        await session.execute(
            insert(TelegramOutbox)
            .values(
                dedupe_key=f"{PRICE_UPDATED_KIND}:{source_key}:{revision}:{chat_id}",
                chat_id=chat_id,
                supplier_id=supplier.id,
                text=note,
                kind=PRICE_UPDATED_KIND,
                status="pending",
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
        )
    await session.flush()


async def maybe_ingest_business_message(
    session: AsyncSession,
    message: dict[str, Any],
    *,
    telegram: TelegramClientProtocol | None = None,
    actor_telegram_id: int | None = None,
) -> None:
    supplier = await _matched_supplier(session, message)
    if supplier is None or message.get("message_id") is None:
        return
    text = _message_text(message)
    when = str(message.get("edit_date") or message.get("date") or "")
    revision = business_revision(int(message["message_id"]), when, text)
    result = await ingest_bot_price(
        session,
        source_key=str(supplier.bot_source_key),
        ingest_channel="business_update",
        payload=_envelope(supplier, message, revision=revision),
    )
    if result.status == "skipped" and result.error_code == "ingest_disabled":
        if telegram is not None and actor_telegram_id is not None:
            await telegram.send_message(
                int(actor_telegram_id),
                "Сообщение бота поставщика пришло, но приём выключен (SUPPLIER_BOT_INGEST_ENABLED).",
            )
        return
    if result.status != "stored":
        return
    await _queue_feed_notice(
        session,
        supplier=supplier,
        text=text,
        parsed=result.parsed,
        revision=revision,
        actor_telegram_id=actor_telegram_id,
    )
    if telegram is None or not result.parsed:
        return
    from app.services.price_service import rebuild_today_draft

    try:
        draft = await rebuild_today_draft(session, telegram)
    except Exception:
        logger.exception("supplier bot business draft rebuild failed")
        return
    await _queue_price_updated_notice(
        session,
        supplier=supplier,
        draft=draft,
        revision=revision,
        actor_telegram_id=actor_telegram_id,
    )


async def maybe_ingest_business_edit(
    session: AsyncSession,
    message: dict[str, Any],
    *,
    telegram: TelegramClientProtocol | None = None,
) -> bool:
    """True, если это бот поставщика: котировки не трогаем."""
    supplier = await _matched_supplier(session, message)
    if supplier is None or message.get("message_id") is None:
        return False
    await maybe_ingest_business_message(session, message, telegram=telegram)
    return True


async def maybe_note_business_delete(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    telegram: TelegramClientProtocol | None = None,
) -> None:
    """Их бот удаляет прошлый список, когда открыта другая категория.

    Макбуки не пропадают из черновика, когда следом приходит список айфонов.
    """
    del session, payload, telegram


async def business_status_codes(session: AsyncSession, supplier: Supplier) -> list[str]:
    """Коды для экрана источника. В клиентский чат не отправляются."""
    codes: list[str] = []
    connection_id = supplier.bot_business_connection_id
    if not connection_id:
        codes.append("business_not_included")
        return codes
    connection = await session.scalar(
        select(BusinessConnection).where(
            BusinessConnection.business_connection_id == connection_id
        )
    )
    if connection is None or not connection.is_enabled:
        codes.append("business_connection_revoked")
        return codes
    if not connection.can_reply:
        codes.append("business_rights_missing")
    last = await session.scalar(
        select(SupplierBotInbox.telegram_last_at)
        .where(
            SupplierBotInbox.source_key == supplier.bot_source_key,
            SupplierBotInbox.ingest_channel == "business_update",
        )
        .order_by(SupplierBotInbox.telegram_last_at.desc())
        .limit(1)
    )
    if last is not None and datetime.now(UTC) - last > WINDOW:
        codes.append("business_window_expired")
    return codes
