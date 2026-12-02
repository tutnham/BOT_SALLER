"""Только чтения для экранов: списки строк без бизнес-решений.

Здесь нет ни выбора лучшей цены, ни наценки, ни публикации — всё это остаётся в
``best_quote_service`` / ``markup_service`` / сервисах публикации. Эти функции
лишь отдают то, что уже лежит в таблицах, чтобы маршрут не писал SQL сам.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Deal, PendingChat, Quote, Request, RequestPriceSelection


async def pending_chats(session: AsyncSession) -> list[PendingChat]:
    """Новые чаты в порядке появления — то же, что показывает экран бота."""
    result = await session.execute(select(PendingChat).order_by(PendingChat.created_at.desc()))
    return list(result.scalars().all())


async def employee_group_chat_ids(session: AsyncSession, employee_id: int) -> set[int]:
    """Чаты, в которых у сотрудника были заявки: его вид на клиентские беседы."""
    rows = await session.execute(
        select(Request.group_chat_id).where(Request.employee_id == employee_id).distinct()
    )
    return {int(chat_id) for (chat_id,) in rows.all()}


async def request_quotes(session: AsyncSession, request_id: int) -> list[Quote]:
    result = await session.execute(
        select(Quote)
        .options(selectinload(Quote.supplier))
        .where(Quote.request_id == request_id)
        .order_by(Quote.price_initial.asc(), Quote.id.asc())
    )
    return list(result.scalars().all())


async def published_client_price(session: AsyncSession, request_id: int) -> Decimal | None:
    """Клиентская цена из опубликованного выбора, если он есть."""
    value = await session.scalar(
        select(RequestPriceSelection.client_unit_price)
        .where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == "published",
        )
        .order_by(RequestPriceSelection.id.desc())
        .limit(1)
    )
    return None if value is None else Decimal(value)


async def deal_for_request(session: AsyncSession, request_id: int) -> Deal | None:
    result = await session.execute(select(Deal).where(Deal.request_id == request_id))
    return result.scalars().first()
