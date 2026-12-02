"""Контракт денег в API мини-аппа: строки внутри JSON, Decimal внутри кода."""

from __future__ import annotations

from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Quote
from app.miniapp import serialize
from app.miniapp.schemas import parse_money
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    init_data,
    make_quote,
    make_request,
    miniapp_client,  # noqa: F401
    money_keys,
)


def test_serialize_money_is_string() -> None:
    assert serialize.money(Decimal("85000.50")) == "85000.50"
    assert serialize.money(None) is None


@pytest.mark.parametrize("raw", ["85000,50", " 85 000.50 ", "85000.50"])
def test_parse_money_accepts_decimal_strings(raw: str) -> None:
    assert parse_money(raw) == Decimal("85000.50")


def test_parse_money_rejects_non_finite() -> None:
    for raw in ("NaN", "Infinity", "abc"):
        with pytest.raises(ValueError):
            parse_money(raw)


async def test_request_card_returns_money_as_strings(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(db_session, request_id=request.id, supplier_id=seed_suppliers[0].id)
    login = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID)}
    )
    assert login.status_code == 200, login.text

    response = await miniapp_client.get(f"/miniapp/requests/{request.id}")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert money_keys(payload) == []
    price = payload["quotes"][0]["price_initial"]
    assert isinstance(price, str)
    assert Decimal(price) == Decimal("85000.00")


async def test_list_and_card_have_no_float_money(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(
        db_session,
        request_id=request.id,
        supplier_id=seed_suppliers[0].id,
        price=Decimal("1234.56"),
    )
    login = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID)}
    )
    assert login.status_code == 200, login.text
    for path in ("/miniapp/requests?scope=own", f"/miniapp/requests/{request.id}"):
        response = await miniapp_client.get(path)
        assert response.status_code == 200, response.text
        assert money_keys(response.json()) == [], path


async def test_numeric_price_in_body_is_422(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
) -> None:
    """JSON-число в поле цены отбивается на входе и не успевает стать float."""
    request = await make_request(db_session, employee_id=seed_employee.id)
    login = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID)}
    )
    assert login.status_code == 200, login.text
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/setprice", json={"price": 85000.5}
    )
    assert response.status_code == 422
    quotes = await db_session.scalars(select(Quote).where(Quote.request_id == request.id))
    assert list(quotes) == []
