"""Меню и права: роли дают разные экраны, а флаг читает сервер, не фронтенд."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Employee, Owner
from app.miniapp import labels
from app.miniapp.principal import DENIED
from tests.conftest import rfq_off  # noqa: F401
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    login,
    make_request,
    miniapp_client,  # noqa: F401
)

OWNER_ONLY_GETS = [
    "/miniapp/employees",
    "/miniapp/markups",
    "/miniapp/pending-chats",
    "/miniapp/dead-letters",
    "/miniapp/reports/day",
]


async def _nav_keys(client: AsyncClient, tg_id: int) -> set[str]:
    await login(client, tg_id)
    profile = (await client.get("/miniapp/me")).json()
    return {item["key"] for item in profile["nav"]}


@pytest.mark.asyncio
async def test_owner_and_employee_have_different_menus(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
    seed_employee: Employee,
) -> None:
    employee_nav = await _nav_keys(miniapp_client, EMPLOYEE_TG_ID)
    owner_nav = await _nav_keys(miniapp_client, OWNER_TG_ID)

    assert employee_nav == {"requests", "new", "conversations", "price", "pending"}
    assert {"price", "reports", "dlq", "suppliers", "employees", "markups", "business"} <= owner_nav
    # Тот же экран называется по-разному: «Мои заявки» против «Заявки».
    assert labels.BOT_LABELS["my_requests"] != labels.BOT_LABELS["requests"]


@pytest.mark.asyncio
async def test_nav_labels_come_from_the_bot(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    nav = (await miniapp_client.get("/miniapp/me")).json()["nav"]
    known = set(labels.BOT_LABELS.values())
    assert [item for item in nav if item["label"] not in known] == []
    assert len({item["key"] for item in nav}) == len(nav)


@pytest.mark.asyncio
async def test_rfq_off_removes_inbox_and_business_from_menu(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
    rfq_off: None,  # noqa: F811
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    profile = (await miniapp_client.get("/miniapp/me")).json()
    keys = {item["key"] for item in profile["nav"]}
    assert profile["flags"]["supplier_rfq_enabled"] is False
    assert "pending" not in keys
    assert "business" not in keys


@pytest.mark.asyncio
async def test_owner_only_screens_reject_employee(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_employee: Employee,
    seed_owner: Owner,
    db_session: AsyncSession,
) -> None:
    await make_request(session=db_session, employee_id=int(seed_employee.id))
    await login(miniapp_client, EMPLOYEE_TG_ID)
    for path in OWNER_ONLY_GETS:
        response = await miniapp_client.get(path)
        assert response.status_code == 403, path
        assert response.json()["detail"] == DENIED, path
    # Экран Business существует только при рассылке и только у владельца.
    assert (await miniapp_client.get("/miniapp/business")).status_code == 403


@pytest.mark.asyncio
async def test_owner_only_screens_answer_for_owner(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
    seed_employee: Employee,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    for path in OWNER_ONLY_GETS:
        response = await miniapp_client.get(path)
        assert response.status_code == 200, f"{path}: {response.text}"


@pytest.mark.asyncio
async def test_menu_button_needs_url_and_a_capable_client(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Живой Bot API из тестов не вызывается: без URL — 409, без метода клиента — 501."""
    await login(miniapp_client, OWNER_TG_ID)
    monkeypatch.delenv("MINIAPP_URL", raising=False)
    get_settings.cache_clear()
    response = await miniapp_client.post("/miniapp/menu-button")
    assert response.status_code == 409

    monkeypatch.setenv("MINIAPP_URL", "https://bot.example.com/miniapp/")
    get_settings.cache_clear()
    response = await miniapp_client.post("/miniapp/menu-button")
    assert response.status_code == 501, response.text


@pytest.mark.asyncio
async def test_clear_menu_button_needs_capable_client(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner: Owner,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.delete("/miniapp/menu-button")
    assert response.status_code == 501, response.text
