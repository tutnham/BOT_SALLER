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

from app.db.models import (
    ClientGroup,
    ClientGroupAssignment,
    Deal,
    Employee,
    PendingChat,
    Quote,
    RequestPriceSelection,
)


async def pending_chats(session: AsyncSession) -> list[PendingChat]:
    """Новые чаты в порядке появления — то же, что показывает экран бота."""
    result = await session.execute(select(PendingChat).order_by(PendingChat.created_at.desc()))
    return list(result.scalars().all())


async def employee_group_chat_ids(session: AsyncSession, employee_id: int) -> set[int]:
    rows = await session.execute(
        select(ClientGroup.chat_id)
        .join(ClientGroupAssignment, ClientGroupAssignment.client_group_id == ClientGroup.id)
        .where(ClientGroupAssignment.employee_id == employee_id)
    )
    return {int(chat_id) for (chat_id,) in rows.all()}


async def suggested_employee_id(session: AsyncSession, chat_id: int) -> int | None:
    """Активный сотрудник, которому назначена беседа: заявка открывается предвыбранной."""
    assigned = await session.scalar(
        select(ClientGroupAssignment.employee_id)
        .join(Employee, Employee.id == ClientGroupAssignment.employee_id)
        .join(ClientGroup, ClientGroup.id == ClientGroupAssignment.client_group_id)
        .where(ClientGroup.chat_id == chat_id, Employee.active.is_(True))
        .order_by(ClientGroupAssignment.employee_id)
        .limit(1)
    )
    return int(assigned) if assigned is not None else None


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
