"""Business-канал бота поставщика: чтение диалога, без заказа и без handle_reply."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    BusinessConnection,
    ChannelSkuPrice,
    ParsedItem,
    RawPrice,
    RequestPriceSelection,
    Supplier,
    SupplierBotInbox,
)
from app.services.channel_sku_price_service import PRICE_REASON
from app.services.supplier_bot_ingest import ingest_bot_price
from app.utils.business_time import get_business_day_bounds

WINDOW = timedelta(hours=24)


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
    supplier = await session.scalar(
        select(Supplier).where(
            Supplier.bot_peer_id == int(chat_id),
            Supplier.bot_business_connection_id == str(connection_id),
            Supplier.bot_enabled.is_(True),
            Supplier.bot_source_key.is_not(None),
        )
    )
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
            "max_age_hours": 24,
            "oldest_part_at": moment.isoformat(),
            "within_business_day": within,
        },
        "collected_at": datetime.now(UTC).isoformat(),
    }


async def maybe_ingest_business_message(
    session: AsyncSession,
    message: dict[str, Any],
) -> None:
    supplier = await _matched_supplier(session, message)
    if supplier is None or message.get("message_id") is None:
        return
    text = _message_text(message)
    when = str(message.get("edit_date") or message.get("date") or "")
    revision = business_revision(int(message["message_id"]), when, text)
    await ingest_bot_price(
        session,
        source_key=str(supplier.bot_source_key),
        ingest_channel="business_update",
        payload=_envelope(supplier, message, revision=revision),
    )


async def maybe_ingest_business_edit(
    session: AsyncSession,
    message: dict[str, Any],
) -> bool:
    """True, если это бот поставщика: котировки не трогаем."""
    supplier = await _matched_supplier(session, message)
    if supplier is None or message.get("message_id") is None:
        return False
    await maybe_ingest_business_message(session, message)
    return True


async def maybe_note_business_delete(
    session: AsyncSession,
    payload: dict[str, Any],
) -> None:
    supplier = await _matched_supplier(session, payload)
    if supplier is None:
        return
    message_ids = payload.get("message_ids") or []
    if not isinstance(message_ids, list):
        return
    for message_id in message_ids:
        raws = (
            await session.scalars(
                select(RawPrice).where(
                    RawPrice.supplier_id == supplier.id,
                    RawPrice.source_kind == "supplier_bot_business",
                    RawPrice.source_post_id == int(message_id),
                )
            )
        ).all()
        for raw in raws:
            published = await _published_to_client(session, raw.id)
            if not published:
                await session.execute(
                    update(ParsedItem)
                    .where(ParsedItem.raw_price_id == raw.id)
                    .values(condition="superseded:deleted")
                )
                item_ids = (
                    await session.scalars(
                        select(ParsedItem.id).where(ParsedItem.raw_price_id == raw.id)
                    )
                ).all()
                if item_ids:
                    await session.execute(
                        update(ChannelSkuPrice)
                        .where(ChannelSkuPrice.parsed_item_id.in_(item_ids))
                        .values(invalidated_at=datetime.now(UTC))
                    )
            inbox = await session.scalar(
                select(SupplierBotInbox)
                .where(SupplierBotInbox.raw_price_id == raw.id)
                .order_by(SupplierBotInbox.id.desc())
                .limit(1)
            )
            if inbox is not None:
                inbox.error_code = (
                    "bot_deleted_after_publish" if published else "bot_deleted"
                )
    await session.flush()


async def _published_to_client(session: AsyncSession, raw_price_id: int) -> bool:
    row_id = await session.scalar(
        select(RequestPriceSelection.id)
        .join(
            ChannelSkuPrice,
            ChannelSkuPrice.canonical_sku_key == RequestPriceSelection.canonical_sku_key,
        )
        .join(ParsedItem, ParsedItem.id == ChannelSkuPrice.parsed_item_id)
        .where(
            ParsedItem.raw_price_id == raw_price_id,
            RequestPriceSelection.status == "published",
            RequestPriceSelection.selection_reason == PRICE_REASON,
        )
        .limit(1)
    )
    return row_id is not None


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
