"""SUPPLIER_RFQ_ENABLED=false: экраны рассылки закрыты и в меню, и в маршрутах."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import app.application.manual_bind as manual_bind
import app.miniapp.routes.requests as request_routes
import app.services.bargain_service as bargain_service
from app.miniapp.principal import DENIED
from app.services.recheck_service import RECHECK_HOURS_DEFAULT
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    Spy,
    login,
    make_request,
    miniapp_client,  # noqa: F401
    spy_through,
)

RFQ_OFF_TEXT = "Рассылка поставщикам отключена"


async def test_rfq_off_blocks_bargain_and_recheck(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
    rfq_off,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    bargain = Spy().install(monkeypatch, bargain_service, "start_bargain")
    recheck = Spy().install(monkeypatch, request_routes, "schedule_recheck")
    await login(miniapp_client, EMPLOYEE_TG_ID)

    for path, body in (
        (f"/miniapp/requests/{request.id}/bargain", {"target_price": "80000"}),
        (f"/miniapp/requests/{request.id}/recheck", {}),
    ):
        response = await miniapp_client.post(path, json=body)
        assert response.status_code == 403, path
        assert RFQ_OFF_TEXT in response.json()["detail"], path
    assert bargain.calls == [] and recheck.calls == []


async def test_rfq_off_hides_actions_in_card(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    rfq_off,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    body = (await miniapp_client.get(f"/miniapp/requests/{request.id}")).json()
    keys = {item["key"] for item in body["actions"]}
    assert keys == {"lookup", "deal", "cancel"}


async def test_rfq_on_reaches_the_service(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Флаг по умолчанию true: маршрут доходит до существующего сервиса, а не дублирует его."""
    request = await make_request(db_session, employee_id=seed_employee.id)
    spy = spy_through(monkeypatch, request_routes, "schedule_recheck")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(f"/miniapp/requests/{request.id}/recheck", json={})
    assert response.status_code == 200, response.text
    assert len(spy.calls) == 1
    assert spy.calls[0]["kwargs"]["request_id"] == request.id
    assert spy.calls[0]["kwargs"]["hours"] == RECHECK_HOURS_DEFAULT


async def test_rfq_off_blocks_inbox_and_business(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_employee,
    seed_owner,
    rfq_off,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bind = Spy().install(monkeypatch, manual_bind, "manual_bind_message")
    await login(miniapp_client, OWNER_TG_ID)
    assert (await miniapp_client.get("/miniapp/pending-items")).status_code == 403
    assert (
        await miniapp_client.post("/miniapp/pending-items/1/bind", json={"request_id": 1})
    ).status_code == 403
    assert (await miniapp_client.get("/miniapp/business")).status_code == 403
    assert bind.calls == []


async def test_rfq_off_removes_menu_items(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_employee,
    seed_owner,
    rfq_off,
) -> None:
    employee = await login(miniapp_client, EMPLOYEE_TG_ID)
    assert "pending" not in {item["key"] for item in employee["nav"]}
    assert employee["flags"]["supplier_rfq_enabled"] is False

    miniapp_client.cookies.clear()
    owner = await login(miniapp_client, OWNER_TG_ID)
    keys = {item["key"] for item in owner["nav"]}
    assert "business" not in keys
    assert {"price", "reports", "dlq", "employees"} <= keys


async def test_rfq_off_still_never_bypasses_session(
    miniapp_client: AsyncClient, seed_employee, rfq_off  # noqa: F811
) -> None:
    """403 без сессии — одна русская фраза, без деталей и независимо от флага."""
    response = await miniapp_client.post(
        "/miniapp/requests/1/bargain", json={"target_price": "1"}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == DENIED
