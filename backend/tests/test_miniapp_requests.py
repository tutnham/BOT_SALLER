"""Маршруты заявок вызывают существующие сервисы, а не свою копию правил."""

from __future__ import annotations

from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.miniapp.routes.requests as routes
from app.db.models import Employee, Quote, QuoteSource, RequestStatus
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    Spy,
    init_data,
    make_quote,
    make_request,
    miniapp_client,  # noqa: F401
    spy_through,
)


async def _login(client: AsyncClient, tg_id: int = EMPLOYEE_TG_ID) -> None:
    response = await client.post("/miniapp/session", json={"init_data": init_data(tg_id)})
    assert response.status_code == 200, response.text


async def test_create_calls_request_service(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    seed_employee,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)

    class Outcome:
        requests = [request]
        sent_count = 0

    spy = Spy(Outcome()).install(monkeypatch, routes, "create_request")
    await _login(miniapp_client)
    response = await miniapp_client.post(
        "/miniapp/requests",
        json={"source_text": "iPhone 17 256GB", "group_chat_id": -1001234567890},
    )
    assert response.status_code == 200, response.text
    assert len(spy.calls) == 1
    kwargs = spy.calls[0]["kwargs"]
    assert kwargs["employee_id"] == seed_employee.id
    assert kwargs["group_chat_id"] == -1001234567890
    assert kwargs["source_text"] == "iPhone 17 256GB"
    assert response.json()["items"][0]["id"] == request.id


async def test_setprice_calls_upsert_quote_with_manual_source(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/setprice",
        json={"price": "85000.50", "supplier_id": seed_suppliers[0].id},
    )
    assert response.status_code == 200, response.text
    quote = (
        await db_session.execute(select(Quote).where(Quote.request_id == request.id))
    ).scalar_one()
    assert quote.source is QuoteSource.manual
    assert quote.confidence == 1.0
    assert quote.price_initial == Decimal("85000.50")
    assert str(response.json()["quote"]["price_initial"]) == "85000.50"


async def test_setprice_infers_single_supplier(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id
    )
    spy = spy_through(monkeypatch, routes, "resolve_manual_price_supplier")
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/setprice", json={"price": "90000"}
    )
    assert response.status_code == 200, response.text
    assert len(spy.calls) == 1, "правило выбора поставщика живёт в сервисе, не в маршруте"


async def test_setprice_without_supplier_or_quotes_asks(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/setprice", json={"price": "90000"}
    )
    assert response.status_code == 409
    assert str(request.id) in response.json()["detail"]


async def test_setprice_on_closed_request_is_409(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
) -> None:
    request = await make_request(
        db_session, employee_id=seed_employee.id, status=RequestStatus.closed
    )
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/setprice",
        json={"price": "90000", "supplier_id": seed_suppliers[0].id},
    )
    assert response.status_code == 409


async def test_cancel_calls_service(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    spy = Spy(None).install(monkeypatch, routes, "cancel_request")
    await _login(miniapp_client)
    response = await miniapp_client.post(f"/miniapp/requests/{request.id}/cancel")
    assert response.status_code == 200, response.text
    assert spy.calls[0]["kwargs"] == {"request_id": request.id}
    assert "отменена" in response.json()["bot_text"]


async def test_deal_calls_service(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    spy = Spy(
        type(
            "Deal",
            (),
            {
                "id": 1,
                "request_id": request.id,
                "chosen_supplier_id": seed_suppliers[0].id,
                "final_price": Decimal("90000"),
                "client_unit_price": None,
                "purchased_qty": None,
                "outcome": None,
                "closed_at": None,
            },
        )()
    ).install(monkeypatch, routes, "create_deal")
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/deal",
        json={"supplier_id": seed_suppliers[0].id, "final_price": "90000"},
    )
    assert response.status_code == 200, response.text
    kwargs = spy.calls[0]["kwargs"]
    assert kwargs["request_id"] == request.id
    assert kwargs["final_price"] == Decimal("90000")
    assert kwargs["final_price"].__class__ is Decimal


async def test_deal_without_supplier_uses_selection(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    spy = Spy(
        type(
            "Deal",
            (),
            {
                "id": 2,
                "request_id": request.id,
                "chosen_supplier_id": None,
                "final_price": Decimal("90000"),
                "client_unit_price": None,
                "purchased_qty": None,
                "outcome": None,
                "closed_at": None,
            },
        )()
    ).install(monkeypatch, routes, "create_deal_from_selection")
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/deal", json={"final_price": "90000"}
    )
    assert response.status_code == 200, response.text
    assert spy.calls[0]["kwargs"]["final_price"] == Decimal("90000")


async def test_deal_no_price_source_maps_to_bot_text(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/deal", json={"final_price": "90000"}
    )
    assert response.status_code == 409
    assert "источник цены" in response.json()["detail"]


async def test_detail_exposes_bot_card_and_actions(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(db_session, request_id=request.id, supplier_id=seed_suppliers[0].id)
    await _login(miniapp_client)
    response = await miniapp_client.get(f"/miniapp/requests/{request.id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["card"], str) and body["card"]
    keys = {item["key"] for item in body["actions"]}
    assert {"deal", "cancel"} <= keys


async def test_employee_cannot_see_foreign_request(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
) -> None:
    other_employee = Employee(telegram_id=100100102, name="Other Employee", active=True)
    db_session.add(other_employee)
    await db_session.flush()
    other = await make_request(db_session, employee_id=other_employee.id)
    await _login(miniapp_client)
    response = await miniapp_client.get(f"/miniapp/requests/{other.id}")
    assert response.status_code == 404
    listed = await miniapp_client.get("/miniapp/requests?scope=all")
    assert listed.status_code == 200, listed.text
    assert listed.json()["scope"] == "own"
    assert other.id not in {item["id"] for item in listed.json()["items"]}


async def test_owner_sees_all_requests(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await _login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.get("/miniapp/requests?scope=all")
    assert response.status_code == 200, response.text
    assert request.id in {item["id"] for item in response.json()["items"]}
