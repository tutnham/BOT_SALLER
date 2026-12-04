"""Admin alert helper for critical backend failures."""

from __future__ import annotations

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Owner
from app.telegram.client import TelegramClientProtocol, TelegramSendError


async def send_admin_alert(
    text: str,
    *,
    telegram: TelegramClientProtocol,
) -> None:
    """Send alert to ADMIN_ALERT_CHAT_ID; no-op when unset or send fails."""
    settings = get_settings()
    chat_id = settings.admin_alert_chat_id
    if chat_id is None:
        logger.warning("ADMIN_ALERT_CHAT_ID unset; dropping admin alert")
        return
    try:
        await telegram.send_message(int(chat_id), text)
    except TelegramSendError as exc:
        logger.warning("Failed to send admin alert to chat_id={}: {}", chat_id, exc)
    except Exception as exc:
        logger.warning(
            "Unexpected error sending admin alert to chat_id={}: {}",
            chat_id,
            exc,
        )


async def notify_operators(
    session: AsyncSession,
    text: str,
    *,
    telegram: TelegramClientProtocol,
    reply_markup: dict | None = None,
) -> int:
    """Notify admin alert chat and owners with dm_ok. Returns successful sends."""
    from app.services.price_service import resolve_price_draft_destinations

    destinations = await resolve_price_draft_destinations(session)
    settings = get_settings()
    if settings.admin_alert_chat_id is not None:
        admin_id = int(settings.admin_alert_chat_id)
        if admin_id not in destinations:
            destinations = [admin_id, *destinations]

    if not destinations:
        logger.warning("No operator destinations; dropping notify")
        return 0

    delivered = 0
    for chat_id in destinations:
        try:
            await telegram.send_message(int(chat_id), text, reply_markup=reply_markup)
        except TelegramSendError as exc:
            logger.warning("Failed operator notify chat_id={}: {}", chat_id, exc)
            continue
        delivered += 1
    return delivered


async def notify_request_staff(
    session: AsyncSession,
    *,
    employee_id: int,
    client_group_id: int,
    text: str,
    telegram: TelegramClientProtocol,
    reply_markup: dict | None = None,
    reply_chat_id: int | None = None,
) -> int:
    """Служебное уведомление сотруднику заявки и операторам.

    Клиентская группа пропускается. Явный reply_chat_id доставляется туда,
    где набрали /ask, в том числе в эту группу.
    """
    from app.db.models import Employee

    blocked = int(client_group_id)
    explicit = int(reply_chat_id) if reply_chat_id is not None else None
    destinations: list[int] = []
    employee = await session.get(Employee, employee_id)
    employee_chat = (
        int(employee.telegram_id) if employee is not None and employee.active else None
    )
    if employee_chat is not None:
        destinations.append(employee_chat)
    destinations.extend(await list_operator_destinations(session))
    if explicit is not None:
        destinations.append(explicit)

    seen: set[int] = set()
    delivered = 0
    for chat_id in destinations:
        if chat_id in seen:
            continue
        # Чат заказчика закрыт, кроме чата, где набрали команду.
        # Личный чат сотрудника — нет, даже если заявка привязана к его telegram_id.
        if chat_id == blocked and chat_id != employee_chat and chat_id != explicit:
            continue
        seen.add(chat_id)
        try:
            await telegram.send_message(int(chat_id), text, reply_markup=reply_markup)
        except TelegramSendError as exc:
            logger.warning(
                "request staff notice failed chat_id={} employee_id={}: {}",
                chat_id,
                employee_id,
                exc,
            )
            continue
        delivered += 1
    if delivered == 0:
        logger.warning(
            "request staff notice dropped employee_id={} client_group_id={}",
            employee_id,
            client_group_id,
        )
    return delivered


async def list_operator_destinations(session: AsyncSession) -> list[int]:
    result = await session.execute(select(Owner.telegram_id).where(Owner.dm_ok.is_(True)))
    ids = [int(row) for row in result.scalars().all()]
    settings = get_settings()
    if settings.admin_alert_chat_id is not None:
        ids.insert(0, int(settings.admin_alert_chat_id))
    seen: set[int] = set()
    unique: list[int] = []
    for chat_id in ids:
        if chat_id not in seen:
            seen.add(chat_id)
            unique.append(chat_id)
    return unique
