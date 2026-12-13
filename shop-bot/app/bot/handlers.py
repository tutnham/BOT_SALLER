"""Webhook: /start, кнопки фото, приём снимка, статус заказа."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import ShopOrder, ShopProduct, ShopSyncState
from app.services.orders import order_card
from app.services.photos import largest_file_id, parse_callback, photo_keyboard
from app.services.sync_service import missing_photo_products
from app.telegram.client import TelegramClient, TelegramSendError


def _chat_id(payload: dict) -> int | None:
    chat = payload.get("chat")
    if isinstance(chat, dict) and chat.get("id") is not None:
        return int(chat["id"])
    return None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def handle_update(
    session: AsyncSession,
    telegram: TelegramClient,
    update: dict,
    settings: Settings,
) -> None:
    if isinstance(update.get("callback_query"), dict):
        await _on_callback(session, telegram, update["callback_query"], settings)
        return
    message = update.get("message")
    if not isinstance(message, dict):
        return
    if isinstance(message.get("photo"), list):
        await _on_photo(session, telegram, message, settings)
        return
    text = message.get("text")
    if isinstance(text, str) and text.startswith("/start"):
        await _on_start(telegram, message, settings)


async def _on_start(telegram: TelegramClient, message: dict, settings: Settings) -> None:
    chat_id = _chat_id(message)
    if chat_id is None:
        return
    markup = None
    if settings.miniapp_url:
        markup = {
            "inline_keyboard": [
                [{"text": "Открыть витрину", "web_app": {"url": settings.miniapp_url}}]
            ]
        }
    await telegram.send_message(
        chat_id,
        "Витрина техники. Откройте каталог и оформите заказ.",
        reply_markup=markup,
    )


async def _answer(telegram: TelegramClient, callback_id: str, text: str | None = None) -> None:
    try:
        await telegram.answer_callback_query(callback_id, text=text)
    except TelegramSendError:
        logger.info("callback answer skipped")


async def _on_callback(
    session: AsyncSession,
    telegram: TelegramClient,
    callback: dict,
    settings: Settings,
) -> None:
    callback_id = str(callback.get("id") or "")
    parsed = parse_callback(str(callback.get("data") or ""))
    message = callback.get("message") if isinstance(callback.get("message"), dict) else {}
    chat_id = _chat_id(message)
    user = callback.get("from") if isinstance(callback.get("from"), dict) else {}
    user_id = int(user["id"]) if user.get("id") is not None else None
    if parsed is None or chat_id is None:
        await _answer(telegram, callback_id)
        return
    kind = parsed[0]
    if kind in {"img", "page"}:
        if settings.shop_owners_chat_id is None or chat_id != settings.shop_owners_chat_id:
            await _answer(telegram, callback_id, "Только в чате владельцев")
            return
        if kind == "page":
            await _show_photo_page(session, telegram, chat_id, int(parsed[1]), settings)
            await _answer(telegram, callback_id)
            return
        await _arm_photo(session, telegram, int(parsed[1]), user_id, settings)
        await _answer(telegram, callback_id, "Пришлите фото сюда")
        return
    if settings.shop_staff_chat_id is None or chat_id != settings.shop_staff_chat_id:
        await _answer(telegram, callback_id, "Только в чате сотрудников")
        return
    await _set_order_status(session, telegram, chat_id, int(parsed[2]), parsed[1])
    await _answer(telegram, callback_id)


async def _show_photo_page(
    session: AsyncSession,
    telegram: TelegramClient,
    chat_id: int,
    page: int,
    settings: Settings,
) -> None:
    rows = await missing_photo_products(session)
    state = await session.get(ShopSyncState, 1)
    text, markup = photo_keyboard([(int(row.id), row.title) for row in rows], page)
    if not rows:
        text, markup = "У всех карточек есть фото.", {"inline_keyboard": []}
    message_id = state.photo_message_id if state else None
    if message_id:
        await telegram.edit_message_text(chat_id, int(message_id), text, reply_markup=markup)
    else:
        sent = await telegram.send_message(chat_id, text, reply_markup=markup)
        if state is None:
            state = ShopSyncState(id=1, photo_message_id=sent)
            session.add(state)
        else:
            state.photo_message_id = sent
    await session.commit()


async def _arm_photo(
    session: AsyncSession,
    telegram: TelegramClient,
    product_id: int,
    user_id: int | None,
    settings: Settings,
) -> None:
    if user_id is None or settings.shop_owners_chat_id is None:
        return
    product = await session.get(ShopProduct, product_id)
    if product is None or not product.active:
        return
    if product.image_file_id:
        await telegram.send_message(settings.shop_owners_chat_id, f"Фото уже есть: {product.title}")
        return
    until = datetime.now(UTC) + timedelta(minutes=settings.photo_wait_minutes)
    await session.execute(
        update(ShopProduct)
        .where(ShopProduct.awaiting_photo_user_id == user_id)
        .values(awaiting_photo_user_id=None, awaiting_photo_until=None)
    )
    product.awaiting_photo_user_id = user_id
    product.awaiting_photo_until = until
    await session.commit()
    await telegram.send_message(
        settings.shop_owners_chat_id,
        f"Жду фото для «{product.title}». Пришлите одним сообщением.",
    )


async def _on_photo(
    session: AsyncSession,
    telegram: TelegramClient,
    message: dict,
    settings: Settings,
) -> None:
    chat_id = _chat_id(message)
    if settings.shop_owners_chat_id is None or chat_id != settings.shop_owners_chat_id:
        return
    user = message.get("from") if isinstance(message.get("from"), dict) else {}
    if user.get("id") is None:
        return
    user_id = int(user["id"])
    file_id = largest_file_id(message["photo"])
    if not file_id:
        return
    now = datetime.now(UTC)
    waiting = list(
        (
            await session.scalars(
                select(ShopProduct).where(ShopProduct.awaiting_photo_user_id == user_id)
            )
        ).all()
    )
    fresh = [
        row
        for row in waiting
        if _as_utc(row.awaiting_photo_until) is not None and _as_utc(row.awaiting_photo_until) > now
    ]
    if not fresh:
        await telegram.send_message(chat_id, "Сначала нажмите кнопку позиции без фото.")
        return
    product = max(fresh, key=lambda row: _as_utc(row.awaiting_photo_until) or now)
    product.image_file_id = file_id
    product.published = bool(product.active)
    product.awaiting_photo_user_id = None
    product.awaiting_photo_until = None
    product.updated_at = now
    await session.commit()
    await telegram.send_message(chat_id, f"Опубликовано: {product.title}")
    await _show_photo_page(session, telegram, chat_id, 0, settings)


async def _set_order_status(
    session: AsyncSession,
    telegram: TelegramClient,
    chat_id: int,
    order_id: int,
    action: str,
) -> None:
    order = await session.get(ShopOrder, order_id)
    if order is None:
        return
    order.status = "confirmed" if action == "ok" else "cancelled"
    await session.commit()
    if order.staff_message_id is None:
        return
    text = order_card(
        order_id=int(order.id),
        status=order.status,
        name=order.name,
        phone=order.phone,
        username=order.username,
        tg_id=int(order.tg_id),
        comment=order.comment,
        items=list(order.items or []),
        total=order.total,
    )
    await telegram.edit_message_text(
        chat_id,
        int(order.staff_message_id),
        text,
        reply_markup={"inline_keyboard": []},
    )
