"""Legacy supplier RFQ inbox removed from runtime."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Employee
from app.telegram.client import TelegramClientProtocol


async def send_pending_inbox(
    session: AsyncSession,
    *,
    chat_id: int,
    telegram: TelegramClientProtocol,
    employee: Employee | None,
    is_owner: bool,
) -> None:
    del session, employee, is_owner
    await telegram.send_message(chat_id, "Неразобранных ответов нет.")


async def handle_inbox_callback(
    session: AsyncSession,
    callback_query: dict[str, Any],
    *,
    telegram: TelegramClientProtocol,
) -> str:
    del session, callback_query, telegram
    return "ignored"