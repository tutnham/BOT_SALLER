"""Запись заказа и карточка в чат сотрудников. Повтор ключа не шлёт второе сообщение."""

from __future__ import annotations

from decimal import Decimal

from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import InitData
from app.db.models import ShopOrder, ShopProduct
from app.services.orders import (
    OrderError,
    OrderLineIn,
    check_idempotency_key,
    normalize_comment,
    normalize_name,
    normalize_phone,
    order_card,
    price_lines,
    status_keyboard,
)
from app.services.sync_service import load_latest_approved
from app.telegram.client import TelegramClient, TelegramSendError


async def _by_key(session: AsyncSession, key: str) -> ShopOrder | None:
    return await session.scalar(select(ShopOrder).where(ShopOrder.idempotency_key == key))


async def place_order(
    session: AsyncSession,
    telegram: TelegramClient,
    *,
    identity: InitData,
    idempotency_key: str,
    name: str,
    phone: str,
    comment: str,
    lines: list[OrderLineIn],
    staff_chat_id: int | None,
) -> tuple[ShopOrder, bool]:
    key = check_idempotency_key(idempotency_key)
    existing = await _by_key(session, key)
    if existing is not None:
        return existing, False
    clean_name = normalize_name(name)
    clean_phone = normalize_phone(phone)
    clean_comment = normalize_comment(comment)
    loaded = await load_latest_approved(session)
    drafts = {item.product_key: item for item in loaded[1]} if loaded else {}
    wanted = {line.product_id for line in lines}
    stored_rows = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.id.in_(wanted)))).all()
    )
    products = {
        int(row.id): (row.product_key, bool(row.active), bool(row.published)) for row in stored_rows
    }
    priced = price_lines(lines, products=products, drafts=drafts)
    order = ShopOrder(
        tg_id=identity.tg_id,
        username=identity.username,
        name=clean_name,
        phone=clean_phone,
        comment=clean_comment,
        items=[line.as_dict() for line in priced.lines],
        total=priced.total,
        status="new",
        idempotency_key=key,
    )
    session.add(order)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raced = await _by_key(session, key)
        if raced is None:
            raise
        return raced, False
    await session.refresh(order)
    if staff_chat_id:
        text = order_card(
            order_id=int(order.id),
            status=order.status,
            name=order.name,
            phone=order.phone,
            username=order.username,
            tg_id=int(order.tg_id),
            comment=order.comment,
            items=list(order.items),
            total=Decimal(str(order.total)),
        )
        try:
            order.staff_message_id = await telegram.send_message(
                staff_chat_id, text, reply_markup=status_keyboard(int(order.id))
            )
            await session.commit()
        except TelegramSendError:
            logger.warning("order {} saved, staff chat delivery failed", order.id)
    return order, True
