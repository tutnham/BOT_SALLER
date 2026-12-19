"""Кто может править витрину: owners или активный employees. Чужие таблицы только читаем."""

from __future__ import annotations

from loguru import logger
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.telegram.client import TelegramClient, TelegramSendError


async def _alert(telegram: TelegramClient | None, settings: Settings, text_value: str) -> None:
    chat_id = settings.shop_owners_chat_id
    if telegram is None or chat_id is None:
        return
    try:
        await telegram.send_message(chat_id, text_value)
    except TelegramSendError:
        logger.error("staff lookup alert was not sent")


async def is_staff(
    session: AsyncSession,
    user_id: int,
    settings: Settings,
    telegram: TelegramClient | None = None,
) -> bool:
    try:
        owner = await session.execute(
            text("SELECT 1 FROM owners WHERE telegram_id = :telegram_id LIMIT 1"),
            {"telegram_id": user_id},
        )
        if owner.first() is not None:
            return True
        worker = await session.execute(
            text(
                "SELECT 1 FROM employees WHERE telegram_id = :telegram_id "
                "AND active = true LIMIT 1"
            ),
            {"telegram_id": user_id},
        )
        return worker.first() is not None
    except DBAPIError as exc:
        await session.rollback()
        reason = str(exc).splitlines()[0][:300]
        logger.error("staff lookup failed: {}", reason)
        await _alert(telegram, settings, f"Чтение owners/employees сломалось, причина {reason}")
        return False
