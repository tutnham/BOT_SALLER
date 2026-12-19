"""Запись заказа и карточка в чат сотрудников. Повтор ключа не шлёт вторую карточку."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import InitData
from app.db.models import ShopOrder, ShopProduct
from app.services.orders import (
    OrderLineIn,
    check_idempotency_key,
    normalize_comment,
    normalize_name,
    normalize_phone,
    order_card,
    price_lines,
    retry_keyboard,
    status_keyboard,
)
from app.db.session import get_session_factory
from app.telegram.client import TelegramClient, TelegramSendError

_background_tasks: set[asyncio.Task[None]] = set()


async def _by_key(session: AsyncSession, tg_id: int, key: str) -> ShopOrder | None:
    return await session.scalar(
        select(ShopOrder).where(ShopOrder.tg_id == tg_id, ShopOrder.idempotency_key == key)
    )


def _card(order: ShopOrder, *, for_customer: bool = False) -> str:
    return order_card(
        order_id=int(order.id),
        status=order.status,
        name=order.name,
        phone=order.phone,
        username=order.username,
        tg_id=int(order.tg_id),
        comment=order.comment,
        items=list(order.items or []),
        total=Decimal(str(order.total)),
        for_customer=for_customer,
    )


async def _alert_owners(
    telegram: TelegramClient,
    owners_chat_id: int | None,
    order_id: int,
    reason: str,
    *,
    notice: str | None = None,
) -> None:
    if owners_chat_id is None:
        logger.error("order {} delivery failed and owners chat is empty: {}", order_id, reason)
        return
    if notice is None:
        notice = f"Заказ #{order_id} сохранён, в чат сотрудников не ушёл, причина {reason}"
    try:
        await telegram.send_message(owners_chat_id, notice, reply_markup=retry_keyboard(order_id))
    except TelegramSendError as exc:
        logger.error("order {} owner alert failed: {}", order_id, exc.description)


async def deliver_staff_card(
    session: AsyncSession,
    telegram: TelegramClient,
    order: ShopOrder,
    *,
    staff_chat_id: int | None,
    owners_chat_id: int | None,
) -> None:
    if order.staff_message_id is not None:
        return
    card = _card(order)
    if staff_chat_id is None:
        logger.error("order {} saved, staff chat is not configured", order.id)
        await _alert_owners(telegram, owners_chat_id, int(order.id), "не задан SHOP_STAFF_CHAT_ID")
        return
    try:
        message_id = await telegram.send_message(
            staff_chat_id, card, reply_markup=status_keyboard(int(order.id))
        )
    except TelegramSendError as exc:
        logger.error("order {} saved, staff chat delivery failed: {}", order.id, exc.description)
        await _alert_owners(telegram, owners_chat_id, int(order.id), exc.description)
        return
    order.staff_message_id = message_id
    await session.commit()


async def deliver_customer_card(
    session: AsyncSession,
    telegram: TelegramClient,
    order: ShopOrder,
    *,
    owners_chat_id: int | None,
) -> None:
    if order.customer_message_id is not None:
        return
    try:
        message_id = await telegram.send_message(int(order.tg_id), _card(order, for_customer=True))
    except TelegramSendError as exc:
        logger.error("order {} saved, customer chat delivery failed: {}", order.id, exc.description)
        await _alert_owners(
            telegram,
            owners_chat_id,
            int(order.id),
            exc.description,
            notice=(
                f"Заказ #{order.id} сохранён, заказчику карточка не ушла, "
                f"причина {exc.description}"
            ),
        )
        return
    order.customer_message_id = message_id
    await session.commit()


async def retry_undelivered_orders(
    session: AsyncSession,
    telegram: TelegramClient,
    *,
    staff_chat_id: int | None,
    owners_chat_id: int | None,
) -> None:
    pending = list(
        (
            await session.scalars(
                select(ShopOrder)
                .where(
                    or_(
                        ShopOrder.staff_message_id.is_(None),
                        ShopOrder.customer_message_id.is_(None),
                    )
                )
                .order_by(ShopOrder.id.asc())
            )
        ).all()
    )
    for order in pending:
        await deliver_staff_card(
            session,
            telegram,
            order,
            staff_chat_id=staff_chat_id,
            owners_chat_id=owners_chat_id,
        )
        await deliver_customer_card(
            session, telegram, order, owners_chat_id=owners_chat_id
        )


async def _finish_existing(
    session: AsyncSession,
    telegram: TelegramClient,
    order: ShopOrder,
    *,
    staff_chat_id: int | None,
    owners_chat_id: int | None,
) -> tuple[ShopOrder, bool]:
    await deliver_staff_card(
        session,
        telegram,
        order,
        staff_chat_id=staff_chat_id,
        owners_chat_id=owners_chat_id,
    )
    await deliver_customer_card(session, telegram, order, owners_chat_id=owners_chat_id)
    return order, False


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
    owners_chat_id: int | None,
) -> tuple[ShopOrder, bool]:
    key = check_idempotency_key(idempotency_key)
    existing = await _by_key(session, identity.tg_id, key)
    if existing is not None:
        return await _finish_existing(
            session,
            telegram,
            existing,
            staff_chat_id=staff_chat_id,
            owners_chat_id=owners_chat_id,
        )
    clean_name = normalize_name(name)
    clean_phone = normalize_phone(phone)
    clean_comment = normalize_comment(comment)
    wanted = {line.product_id for line in lines}
    stored_rows = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.id.in_(wanted)))).all()
    )
    products = {
        int(row.id): (
            bool(row.active),
            bool(row.published) and not bool(row.staff_hidden),
            row.title,
            list(row.variants) if isinstance(row.variants, list) else [],
        )
        for row in stored_rows
    }
    priced = price_lines(lines, products=products)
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
        raced = await _by_key(session, identity.tg_id, key)
        if raced is None:
            raise
        return await _finish_existing(
            session,
            telegram,
            raced,
            staff_chat_id=staff_chat_id,
            owners_chat_id=owners_chat_id,
        )
    await session.refresh(order)
    order_id = int(order.id)

    async def _deliver_in_background() -> None:
        try:
            factory = get_session_factory()
            async with factory() as bg_session:
                persisted = await bg_session.get(ShopOrder, order_id)
                if persisted is None:
                    return
                await deliver_staff_card(
                    bg_session,
                    telegram,
                    persisted,
                    staff_chat_id=staff_chat_id,
                    owners_chat_id=owners_chat_id,
                )
                await deliver_customer_card(
                    bg_session,
                    telegram,
                    persisted,
                    owners_chat_id=owners_chat_id,
                )
        except Exception:
            logger.exception("order {} background delivery failed", order_id)
            await _alert_owners(
                telegram,
                owners_chat_id,
                order_id,
                "внутренняя ошибка доставки",
            )

    task = asyncio.create_task(_deliver_in_background())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return order, True
