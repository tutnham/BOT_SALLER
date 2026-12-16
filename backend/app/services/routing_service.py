"""Inbound chat classification (client group vs supplier chat)."""

from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientGroup, SupplierChat, SupplierChatType

ChatRole = Literal["client_group", "supplier_chat", "unknown"]


async def chat_role(session: AsyncSession, chat_id: int) -> ChatRole:
    """Classify a chat id as client group, supplier chat, or unknown."""
    result = await session.execute(
        select(ClientGroup.id)
        .where(
            ClientGroup.chat_id == chat_id,
            ClientGroup.active.is_(True),
        )
        .limit(1)
    )
    if result.scalar_one_or_none() is not None:
        return "client_group"
    result = await session.execute(
        select(SupplierChat.id).where(
            SupplierChat.chat_id == chat_id,
            SupplierChat.active.is_(True),
            SupplierChat.chat_type != SupplierChatType.business_dm,
        )
    )
    if result.scalar_one_or_none() is not None:
        return "supplier_chat"
    return "unknown"