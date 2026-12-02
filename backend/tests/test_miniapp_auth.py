"""Авторизация мини-аппа: initData, cookie, роль и kill switch."""

from __future__ import annotations

import hashlib
import hmac
import time

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Employee
from app.miniapp import auth
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    STRANGER_TG_ID,
    init_data,
    miniapp_client,  # noqa: F401
    tampered,
)

DENIED = "Доступ к мини-приложению только для сотрудников сервиса."


@pytest_asyncio.fixture
async def seed_inactive_employee(db_session: AsyncSession) -> Employee:
    employee = Employee(telegram_id=100100101, name="Inactive Employee", active=False)
    db_session.add(employee)
    await db_session.flush()
    return employee


async def test_valid_init_data_sets_cookie_and_role(
    miniapp_client: AsyncClient, seed_owner, seed_employee  # noqa: F811
) -> None:
    response = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(OWNER_TG_ID)}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["role"] == "owner"
    assert body["tg_id"] == OWNER_TG_ID
    cookie = response.headers.get("set-cookie", "")
    assert auth.COOKIE_NAME in cookie
    assert "HttpOnly" in cookie and "SameSite" in cookie and "Path=/miniapp" in cookie


async def test_forged_hash_is_rejected(miniapp_client: AsyncClient, seed_employee) -> None:  # noqa: F811
    response = await miniapp_client.post(
        "/miniapp/session", json={"init_data": tampered(init_data(EMPLOYEE_TG_ID))}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == DENIED


async def test_wrong_bot_token_signature_is_rejected(
    miniapp_client: AsyncClient, seed_employee  # noqa: F811
) -> None:
    response = await miniapp_client.post(
        "/miniapp/session",
        json={"init_data": init_data(EMPLOYEE_TG_ID, bot_token="other-token")},
    )
    assert response.status_code == 403


async def test_unknown_telegram_id_is_rejected(miniapp_client: AsyncClient, seed_employee) -> None:  # noqa: F811
    response = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(STRANGER_TG_ID)}
    )
    assert response.status_code == 403


async def test_stale_auth_date_is_rejected(miniapp_client: AsyncClient, seed_employee) -> None:  # noqa: F811
    stale = int(time.time()) - 25 * 3600
    response = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID, auth_date=stale)}
    )
    assert response.status_code == 403


async def test_inactive_employee_is_rejected(
    miniapp_client: AsyncClient, seed_inactive_employee  # noqa: F811
) -> None:
    response = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(seed_inactive_employee.telegram_id)}
    )
    assert response.status_code == 403


async def test_missing_fields_are_rejected(miniapp_client: AsyncClient) -> None:  # noqa: F811
    assert (
        await miniapp_client.post("/miniapp/session", json={"init_data": ""})
    ).status_code == 422
    for raw in ("hash=deadbeef", "auth_date=1", "user=%7B%7D"):
        response = await miniapp_client.post("/miniapp/session", json={"init_data": raw})
        assert response.status_code == 403, raw


async def test_routes_require_session(miniapp_client: AsyncClient, seed_employee) -> None:  # noqa: F811
    assert (await miniapp_client.get("/miniapp/requests")).status_code == 403
    assert (await miniapp_client.get("/miniapp/me")).status_code == 403
    login = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID)}
    )
    assert login.status_code == 200
    assert (await miniapp_client.get("/miniapp/me")).status_code == 200


async def test_kill_switch_blocks_everything(
    miniapp_client: AsyncClient, seed_employee, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("MINIAPP_ENABLED", "false")
    get_settings.cache_clear()
    response = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID)}
    )
    assert response.status_code == 403
    assert (await miniapp_client.get("/miniapp/requests")).status_code == 403


async def test_init_data_header_also_authenticates(
    miniapp_client: AsyncClient, seed_employee  # noqa: F811
) -> None:
    """Фронтенд стартует с header: cookie появляется только после /session."""
    response = await miniapp_client.get(
        "/miniapp/me", headers={auth.INIT_DATA_HEADER: init_data(EMPLOYEE_TG_ID)}
    )
    assert response.status_code == 200
    assert response.json()["role"] == "employee"


def test_secret_key_derivation_order() -> None:
    """Регресс на ошибку, незаметную локально: ключ выводится от "WebAppData", а не от токена."""
    token = "123456:ABC-DEF"
    reference = hmac.new(
        b"WebAppData", token.encode("utf-8"), hashlib.sha256
    ).digest()
    assert auth._secret_key(token) == reference


def test_check_string_is_sorted_and_excludes_hash() -> None:
    raw = init_data(EMPLOYEE_TG_ID, extra={"start_param": "x", "chat_type": "channel"})
    parsed = auth.verify_init_data(raw)
    assert parsed is not None
    assert parsed.tg_id == EMPLOYEE_TG_ID
    assert auth.verify_init_data(raw.replace("hash=", "hash2=")) is None
    assert auth.verify_init_data("a" * 9000) is None


def test_session_token_roundtrip_and_expiry() -> None:
    token = auth.mint_session_token(EMPLOYEE_TG_ID)
    assert auth.parse_session_token(token) == EMPLOYEE_TG_ID
    assert auth.parse_session_token(token + "x") is None
    assert auth.parse_session_token(None) is None
    expired = auth.mint_session_token(EMPLOYEE_TG_ID, now=int(time.time()) - 13 * 3600)
    assert auth.parse_session_token(expired) is None


def test_dev_link_signature_and_url_param_roundtrip() -> None:
    """Скрипт локального превью даёт подпись, которую пропускает та же проверка."""
    from urllib.parse import parse_qs, quote, urlparse

    from scripts.miniapp_dev_link import build_init_data

    raw = build_init_data(tg_id=EMPLOYEE_TG_ID, bot_token=get_settings().telegram_bot_token)
    parsed = auth.verify_init_data(raw)
    assert parsed is not None and parsed.tg_id == EMPLOYEE_TG_ID
    url = "http://localhost:8000/miniapp/?" + "init_data=" + quote(raw, safe="")
    assert parse_qs(urlparse(url).query)["init_data"][0] == raw
