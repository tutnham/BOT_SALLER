"""Служебные цифры «Обзора»: четыре счётчика поверх существующих правил.

Никакого нового бизнес-правила здесь нет: границы клиентской беседы берутся из
``client_transcript_service``, список «открытых» статусов — из ``request_service``,
сумма выкупа — из ``purchase_report_service``. Экран обязан сходиться с ботом.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientGroup, Request
from app.miniapp import serialize
from app.miniapp.deps import Owner, SessionDep
from app.services import purchase_report_service
from app.services.client_transcript_service import client_group_scope_conditions
from app.services.request_service import OPEN_REQUEST_STATUSES

router = APIRouter()


async def _count(session: AsyncSession, stmt: Select[tuple[int]]) -> int:
    return int(await session.scalar(stmt) or 0)


@router.get("/stats")
async def stats(_: Owner, session: SessionDep) -> dict[str, Any]:
    chats_open = await _count(
        session,
        select(func.count())
        .select_from(ClientGroup)
        .where(
            *client_group_scope_conditions(),
            # Плитка считает то же, что лента «Активные»: только незавершённые
            # беседы. Выключатель группы для бота (``active``) здесь ни при чём —
            # иначе плитка расходится с числом строк вкладки.
            ClientGroup.closed_at.is_(None),
        ),
    )
    active = await _count(
        session,
        select(func.count())
        .select_from(Request)
        .where(Request.status.in_(OPEN_REQUEST_STATUSES)),
    )
    total = await _count(session, select(func.count()).select_from(Request))
    deals_today, amount = await purchase_report_service.purchase_totals_for_day(session)
    return {
        "chats_open": chats_open,
        "requests_active": active,
        "requests_closed": total - active,
        "deals_today": deals_today,
        "purchase_amount": serialize.money(amount),
    }
