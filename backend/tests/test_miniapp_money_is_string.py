"""Контракт денег в API мини-аппа: строки внутри JSON, Decimal внутри кода."""

from __future__ import annotations

from decimal import Decimal

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Quote
from app.miniapp import serialize
from app.miniapp.schemas import BargainIn, DealIn, MarkupIn, SetPriceIn, parse_money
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
    await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id
    )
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
    quotes = await db_session.scalars(
        select(Quote).where(Quote.request_id == request.id)
    )
    assert list(quotes) == []


@pytest.mark.parametrize(
    "schema,field",
    [
        (SetPriceIn, "price"),
        (DealIn, "final_price"),
        (DealIn, "client_unit_price"),
        (BargainIn, "target_price"),
        (MarkupIn, "markup_rub"),
    ],
)
@pytest.mark.parametrize(
    "bad",
    [
        "NaN",
        "sNaN",
        "Infinity",
        "-Infinity",
        "abc",
        "",
        " ",
        "-1",
        "0.001",
        "1.234",
        "10000000000",
        "1e99999",
        "1e-99999",
        12.34,
        123,
    ],
)
def test_money_validation_happens_before_handler(schema, field, bad):
    with pytest.raises(ValidationError):
        schema.model_validate({field: bad})


@pytest.mark.parametrize(
    "schema,field",
    [
        (SetPriceIn, "price"),
        (DealIn, "final_price"),
        (DealIn, "client_unit_price"),
        (BargainIn, "target_price"),
    ],
)
def test_price_must_be_positive(schema, field):
    with pytest.raises(ValidationError):
        schema.model_validate({field: "0"})


def test_markup_zero_and_maximum_money_are_exact_decimals():
    assert MarkupIn(markup_rub="0").amount() == Decimal("0.00")
    assert SetPriceIn(price="9 999 999 999,99").amount() == Decimal("9999999999.99")
    assert BargainIn(target_price="1,23").amount() == Decimal("1.23")
    deal = DealIn(final_price="1,23", client_unit_price="2,34", purchased_qty=2)
    assert deal.amount() == Decimal("1.23")
    assert deal.client_amount() == Decimal("2.34")
    assert isinstance(deal.model_dump()["final_price"], str)
    assert isinstance(deal.model_dump()["client_unit_price"], str)


@pytest.mark.parametrize("quantity", [0, -1, 2147483648])
def test_purchased_quantity_positive_and_within_integer_column(quantity):
    with pytest.raises(ValidationError):
        DealIn(final_price="1", purchased_qty=quantity)


@pytest.mark.parametrize("bad", ["NaN", "garbage", "-1", "0", "1.234", "10000000000"])
async def test_invalid_money_returns_422_not_500(
    miniapp_client,  # noqa: F811
    seed_employee,
    bad,
):
    login = await miniapp_client.post(
        "/miniapp/session", json={"init_data": init_data(EMPLOYEE_TG_ID)}
    )
    assert login.status_code == 200
    for action, body in (
        ("setprice", {"price": bad}),
        ("deal", {"final_price": bad}),
        ("deal", {"final_price": "1", "client_unit_price": bad}),
    ):
        response = await miniapp_client.post(
            f"/miniapp/requests/999999/{action}", json=body
        )
        assert response.status_code == 422, response.text
