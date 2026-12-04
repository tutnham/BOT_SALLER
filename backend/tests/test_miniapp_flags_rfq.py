"""SUPPLIER_RFQ_ENABLED=false: экраны рассылки закрыты и в меню, и в маршрутах."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import app.application.manual_bind as manual_bind
import app.miniapp.routes.requests as request_routes
import app.services.bargain_service as bargain_service
from app.db.models import Employee, MessageIn, SupplierMessageItem
from app.miniapp.principal import DENIED
from app.services import supplier_review_service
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
    assert keys == {"lookup", "parser", "deal", "cancel"}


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


async def _pending_item(db_session, supplier, request, message_id=7101):
    message = MessageIn(
        supplier_id=supplier.id,
        tg_message_id=message_id,
        chat_id=supplier.telegram_id,
        raw_text="iPhone 17 256GB 85000",
    )
    db_session.add(message)
    await db_session.flush()
    return await supplier_review_service.ensure_review_item_for_message(
        db_session, message_in=message, candidate_request_ids=[request.id]
    )


@pytest.mark.parametrize("action", ["ignore", "bind"])
async def test_employee_cannot_resolve_foreign_item(
    miniapp_client, db_session, seed_employee, seed_suppliers, monkeypatch, action  # noqa: F811
):
    other = Employee(telegram_id=100100102, name="Other", active=True)
    db_session.add(other)
    await db_session.flush()
    own = await make_request(db_session, employee_id=seed_employee.id)
    foreign = await make_request(db_session, employee_id=other.id)
    item = await _pending_item(db_session, seed_suppliers[0], foreign)
    bind = Spy("ok").install(monkeypatch, manual_bind, "manual_bind_message")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        f"/miniapp/pending-items/{item.id}/{action}", json={"request_id": own.id}
    )
    assert response.status_code == 403, response.text
    await db_session.refresh(item)
    assert item.bind_status == "pending"
    assert bind.calls == []


@pytest.mark.parametrize("outcome", ["request_not_open", "bind_failed", "not_found"])
async def test_failed_bind_keeps_item_pending(
    miniapp_client, db_session, seed_employee, seed_suppliers, monkeypatch, outcome  # noqa: F811
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    item = await _pending_item(db_session, seed_suppliers[0], request)
    Spy(outcome).install(monkeypatch, manual_bind, "manual_bind_message")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        f"/miniapp/pending-items/{item.id}/bind", json={"request_id": request.id}
    )
    assert response.status_code == 409, response.text
    await db_session.refresh(item)
    assert item.bind_status == "pending"
    assert item.resolved_at is None


async def test_employee_own_item_can_be_ignored_and_cannot_be_replayed(
    miniapp_client, db_session, seed_employee, seed_suppliers  # noqa: F811
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    item = await _pending_item(db_session, seed_suppliers[0], request)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    path = f"/miniapp/pending-items/{item.id}/ignore"
    response = await miniapp_client.post(path, json={})
    assert response.status_code == 200, response.text
    await db_session.refresh(item)
    assert item.bind_status == "resolved"
    assert item.bind_method == "ignored"
    assert (await miniapp_client.post(path, json={})).status_code == 409


async def test_pending_pagination_filters_employee_before_limit(
    miniapp_client, db_session, seed_employee, seed_suppliers  # noqa: F811
):
    other = Employee(telegram_id=100100102, name="Other", active=True)
    db_session.add(other)
    await db_session.flush()
    foreign = await make_request(db_session, employee_id=other.id)
    own = await make_request(db_session, employee_id=seed_employee.id)
    for index in range(4):
        await _pending_item(db_session, seed_suppliers[0], foreign, 7200 + index)
    first = await _pending_item(db_session, seed_suppliers[0], own, 7300)
    second = await _pending_item(db_session, seed_suppliers[0], own, 7301)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    data = (await miniapp_client.get("/miniapp/pending-items?limit=1")).json()
    assert [item["id"] for item in data["items"]] == [first.id]
    assert data["has_more"] is True
    data = (await miniapp_client.get("/miniapp/pending-items?limit=1&offset=1")).json()
    assert [item["id"] for item in data["items"]] == [second.id]
    assert data["has_more"] is False


async def test_row_lock_does_not_lock_nullable_eager_join(
    db_session, seed_employee, seed_suppliers
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    item = await _pending_item(db_session, seed_suppliers[0], request)
    locked = await supplier_review_service.lock_pending_item(db_session, item.id)
    assert isinstance(locked, SupplierMessageItem)
    assert locked.message_in.raw_text == "iPhone 17 256GB 85000"
