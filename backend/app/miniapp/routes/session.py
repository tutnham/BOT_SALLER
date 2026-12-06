"""Сессия по initData и профиль со списком экранов."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response

from app.config import get_settings
from app.miniapp import auth, labels
from app.miniapp.config_gate import feature_flags, miniapp_enabled
from app.miniapp.deps import Owner, SessionDep, Staff, TelegramDep
from app.miniapp.errors import denied
from app.miniapp.principal import Principal, log_action, resolve_principal
from app.miniapp.schemas import SessionIn

router = APIRouter()


def profile(principal: Principal) -> dict[str, Any]:
    """Один источник и для /session, и для /me: роль, флаги, подписи, меню."""
    flags = feature_flags()
    return {
        "tg_id": principal.tg_id,
        "role": principal.role,
        "name": principal.name,
        "employee_id": principal.employee_id,
        "flags": flags,
        "nav": labels.nav_for(principal.role, flags),
        **labels.payload(),
    }


@router.get("/labels")
async def get_labels() -> dict[str, Any]:
    """Подписи без сессии: экран отказа и сетевой ошибки рисуются до /session.

    Только словарь статических строк — ни данных, ни ролей, поэтому флаг
    ``MINIAPP_ENABLED`` здесь не проверяется: фраза «доступ закрыт» нужна именно
    когда входа нет.
    """
    return labels.payload()


@router.post("/session")
async def create_session(
    payload: SessionIn,
    response: Response,
    session: SessionDep,
) -> dict[str, Any]:
    if not miniapp_enabled():
        denied()
    init_data = auth.verify_init_data(payload.init_data)
    if init_data is None:
        denied()
    principal = await resolve_principal(session, init_data.tg_id)
    if principal is None:
        denied()
    response.set_cookie(
        key=auth.COOKIE_NAME,
        value=auth.mint_session_token(principal.tg_id),
        max_age=auth.TOKEN_TTL_SECONDS,
        path="/miniapp",
        httponly=True,
        secure=get_settings().miniapp_cookie_secure,
        samesite="strict",
    )
    log_action(principal, "session")
    return profile(principal)


@router.get("/me")
async def me(principal: Staff) -> dict[str, Any]:
    log_action(principal, "me")
    return profile(principal)


@router.post("/menu-button")
async def set_menu_button(
    principal: Owner,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Кнопка меню бота на MINIAPP_URL — только по явному действию владельца."""
    url = get_settings().miniapp_url
    if not url:
        raise HTTPException(
            status_code=409,
            detail="MINIAPP_URL не задан: кнопка меню не устанавливается.",
        )
    setter = getattr(telegram, "set_chat_menu_button", None)
    if setter is None:
        raise HTTPException(status_code=501, detail="Клиент Telegram не умеет setChatMenuButton.")
    result = await setter(url=url)
    log_action(principal, "menu_button_set")
    return {"ok": True, "result": result}


@router.delete("/menu-button")
async def clear_menu_button(
    principal: Owner,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Сброс кнопки меню на стандартную (без web_app). Работает без MINIAPP_URL."""
    resetter = getattr(telegram, "reset_chat_menu_button", None)
    if resetter is None:
        raise HTTPException(
            status_code=501,
            detail="Клиент Telegram не умеет reset_chat_menu_button.",
        )
    result = await resetter()
    log_action(principal, "menu_button_clear")
    return {"ok": True, "result": result}
