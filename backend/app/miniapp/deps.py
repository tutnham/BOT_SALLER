"""Зависимости маршрутов мини-аппа: сессия, роль, клиент Telegram и гейт RFQ."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Request
from app.db.session import get_db
from app.miniapp.principal import Principal, get_principal, require_owner
from app.telegram.client import TelegramClientProtocol, get_telegram_client

SessionDep = Annotated[AsyncSession, Depends(get_db)]
Staff = Annotated[Principal, Depends(get_principal)]
Owner = Annotated[Principal, Depends(require_owner)]


def telegram_client() -> TelegramClientProtocol:
    """Тот же клиент, что у вебхука: mock в тестах подменяет его через set_telegram_client."""
    return get_telegram_client()


TelegramDep = Annotated[TelegramClientProtocol, Depends(telegram_client)]


async def load_request_for_principal(
    session: AsyncSession,
    principal: Principal,
    request_id: int,
) -> Request | None:
    """Право на заявку: сотрудник — только своя (гейт бота), владелец — любая.

    Новых правил здесь нет: для сотрудника вызывается тот же
    ``load_request_for_employee``, что и в хендлерах клавиатуры.
    """
    from app.services.request_service import load_request_for_employee

    if principal.role == "owner":
        return await session.get(Request, request_id)
    if principal.employee_id is None:
        return None
    return await load_request_for_employee(
        session,
        request_id=request_id,
        employee_id=principal.employee_id,
        chat_id=0,
        is_private_chat=True,
    )
