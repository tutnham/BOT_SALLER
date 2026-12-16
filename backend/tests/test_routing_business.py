"""routing_service chat classification."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BusinessConnection, SupplierChat, SupplierChatType
from app.services.admin_service import add_supplier
from app.services.routing_service import chat_role


async def _seed(
    db_session: AsyncSession,
    *,
    telegram_id: int,
    connection_id: str,
) -> tuple:
    supplier = await add_supplier(db_session, name="RouteBiz", telegram_id=telegram_id)
    db_session.add(
        BusinessConnection(
            tg_user_id=800000 + telegram_id % 1000,
            business_connection_id=connection_id,
            can_reply=True,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    biz = SupplierChat(
        supplier_id=supplier.id,
        chat_id=telegram_id,
        chat_type=SupplierChatType.business_dm,
        business_connection_id=connection_id,
        active=True,
        is_default=False,
    )
    db_session.add(biz)
    await db_session.flush()
    return supplier, biz


@pytest.mark.asyncio
async def test_chat_role_ignores_business_dm(
    db_session: AsyncSession,
) -> None:
    _supplier, _ = await _seed(db_session, telegram_id=630007, connection_id="rt_role")
    chats = (
        await db_session.execute(
            select(SupplierChat).where(SupplierChat.chat_id == 630007)
        )
    ).scalars().all()
    for chat in chats:
        if chat.chat_type is SupplierChatType.private:
            chat.active = False
    await db_session.flush()
    assert await chat_role(db_session, 630007) == "unknown"