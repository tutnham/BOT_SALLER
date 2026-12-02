"""Кто такой этот Telegram-пользователь в терминах мини-аппа.

Роль НИКОГДА не берётся из credential: на каждый запрос она пересчитывается по
``owners`` → активным ``employees``, как это делает вебхук. Поэтому деактивация
сотрудника отрезает доступ сразу, даже с валидным cookie.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.miniapp import auth
from app.miniapp.config_gate import miniapp_enabled
from app.templates.messages_ru import render_template
from app.utils.whitelist import get_employee_by_telegram_id, get_owner_by_telegram_id

logger = logging.getLogger(__name__)

Role = Literal["owner", "employee"]
DENIED = render_template("miniapp_access_denied")


@dataclass(frozen=True)
class Principal:
    tg_id: int
    role: Role
    employee_id: int | None
    name: str
    owner_id: int | None = None


async def resolve_principal(session: AsyncSession, tg_id: int) -> Principal | None:
    owner = await get_owner_by_telegram_id(session, tg_id)
    if owner is not None:
        return Principal(
            tg_id=tg_id,
            role="owner",
            employee_id=None,
            name=owner.name or "Владелец",
            owner_id=int(owner.id),
        )
    employee = await get_employee_by_telegram_id(session, tg_id, require_active=True)
    if employee is not None:
        return Principal(
            tg_id=tg_id, role="employee", employee_id=employee.id, name=employee.name or ""
        )
    return None


def log_action(principal: Principal, action: str) -> None:
    """Только id и действие: initData, токен и hash в логи не попадают."""
    logger.info("miniapp action=%s tg_id=%s role=%s", action, principal.tg_id, principal.role)


def _tg_id_from_request(request: Request) -> int | None:
    tg_id = auth.parse_session_token(request.cookies.get(auth.COOKIE_NAME))
    if tg_id is not None:
        return tg_id
    init_data = auth.verify_init_data(request.headers.get(auth.INIT_DATA_HEADER))
    return init_data.tg_id if init_data else None


async def get_principal(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> Principal:
    if not miniapp_enabled():
        raise HTTPException(status_code=403, detail=DENIED)
    tg_id = _tg_id_from_request(request)
    if tg_id is None:
        raise HTTPException(status_code=403, detail=DENIED)
    principal = await resolve_principal(session, tg_id)
    if principal is None:
        raise HTTPException(status_code=403, detail=DENIED)
    return principal


async def require_owner(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.role != "owner":
        raise HTTPException(status_code=403, detail=DENIED)
    return principal


async def require_rfq(principal: Principal = Depends(get_principal)) -> Principal:
    """Экраны рассылки поставщикам: 403 в режиме «цены из прайса».

    Зависит от get_principal, а не проверяется раньше: иначе без сессии флаг
    стало бы можно считать по тексту ошибки.
    """
    from app.config import get_settings

    if not get_settings().supplier_rfq_enabled:
        raise HTTPException(status_code=403, detail=render_template("rfq_disabled"))
    return principal
