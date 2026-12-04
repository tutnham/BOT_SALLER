"""Маршруты заявок вызывают существующие сервисы, а не свою копию правил."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.miniapp.routes.requests as routes
from app.config import get_settings
from app.db.models import (
    AdminAuditLog,
    ClientGroup,
    Deal,
    Employee,
    MiniAppSubmission,
    Quote,
    QuoteSource,
    Request,
    RequestBatch,
    RequestBatchStatus,
    RequestPriceSelection,
    RequestPriceState,
    RequestStatus,
    Supplier,
    TelegramOutbox,
)
from app.db.unit_of_work import caller_owns_transaction, commit_or_flush
from app.miniapp.principal import Principal
from app.miniapp.schemas import RequestCreateIn
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    Spy,
    assign_group,
    init_data,
    make_quote,
    make_request,
    miniapp_client,  # noqa: F401
    spy_through,
)


async def _login(client: AsyncClient, tg_id: int = EMPLOYEE_TG_ID) -> None:
    response = await client.post(
        "/miniapp/session", json={"init_data": init_data(tg_id)}
    )
    assert response.status_code == 200, response.text


async def test_create_calls_request_service(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    seed_employee,
    seed_client_group,
) -> None:
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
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
    assert (
        len(spy.calls) == 1
    ), "правило выбора поставщика живёт в сервисе, не в маршруте"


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
    spy = spy_through(monkeypatch, routes, "confirm_purchase_for_request")
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/deal",
        json={"supplier_id": seed_suppliers[0].id, "final_price": "90000"},
    )
    assert response.status_code == 200, response.text
    kwargs = spy.calls[0]["kwargs"]
    assert kwargs["request"].id == request.id
    assert kwargs["purchase_unit_price"] == Decimal("90000")
    assert kwargs["purchase_unit_price"].__class__ is Decimal
    assert kwargs["actor_telegram_id"] == EMPLOYEE_TG_ID
    assert response.json()["deal"]["purchased_qty"] == 1


async def test_deal_without_supplier_uses_selection(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    selection = RequestPriceSelection(
        request_id=request.id,
        status="published",
        selection_version=1,
        purchase_unit_price=Decimal("88000"),
        client_unit_price=Decimal("92500"),
    )
    db_session.add(selection)
    await db_session.flush()
    spy = spy_through(monkeypatch, routes, "confirm_purchase_for_request")
    await _login(miniapp_client)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/deal", json={"final_price": "90000"}
    )
    assert response.status_code == 200, response.text
    assert spy.calls[0]["kwargs"]["purchase_unit_price"] == Decimal("90000")
    assert Decimal(response.json()["deal"]["client_unit_price"]) == Decimal("92500")
    assert response.json()["deal"]["selection_id"] == selection.id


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
    await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id
    )
    await _login(miniapp_client)
    response = await miniapp_client.get(f"/miniapp/requests/{request.id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["card"], str) and body["card"]
    keys = {item["key"] for item in body["actions"]}
    assert {"deal", "cancel"} <= keys


@pytest.mark.parametrize("tg_id", [EMPLOYEE_TG_ID, OWNER_TG_ID])
async def test_detail_purchase_context_uses_published_snapshot_not_quotes(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_suppliers,
    tg_id: int,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    request.requested_qty = 4
    quote = await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id, qty=20
    )
    db_session.add_all([
        RequestPriceSelection(
            request_id=request.id,
            status="superseded",
            selection_version=1,
            selected_supplier_id=seed_suppliers[1].id,
            purchase_unit_price=Decimal("82000.00"),
        ),
        RequestPriceSelection(
            request_id=request.id,
            status="published",
            selection_version=2,
            selected_supplier_id=seed_suppliers[0].id,
            selected_quote_id=quote.id,
            purchase_unit_price=Decimal("85000.25"),
            client_unit_price=Decimal("92500.75"),
            requested_qty=8,
        ),
        RequestPriceSelection(
            request_id=request.id,
            status="final",
            selection_version=3,
            selected_supplier_id=seed_suppliers[1].id,
            purchase_unit_price=Decimal("81000.00"),
        ),
    ])
    await db_session.flush()
    # The selected quote changed after publication, and another offer is cheaper.
    quote.price_initial = Decimal("91000.00")
    quote.price_bargain = Decimal("79000.00")
    quote.price_final = Decimal("93000.00")
    await make_quote(
        db_session,
        request_id=request.id,
        supplier_id=seed_suppliers[1].id,
        price=Decimal("50000.00"),
        qty=30,
    )
    await _login(miniapp_client, tg_id)
    response = await miniapp_client.get(f"/miniapp/requests/{request.id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["purchase_context"] == {
        "supplier_id": seed_suppliers[0].id,
        "supplier_name": seed_suppliers[0].name,
        "purchase_unit_price": "85000.25",
        "purchased_qty": 4,
    }
    assert body["request"]["client_price"] == "92500.75"
    assert {row["price_initial"] for row in body["quotes"]} == {
        "50000.00", "91000.00"
    }


@pytest.mark.parametrize("tg_id", [EMPLOYEE_TG_ID, OWNER_TG_ID])
@pytest.mark.parametrize("selection_status", [None, "provisional", "final", "superseded"])
async def test_detail_without_published_selection_has_empty_purchase_context(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_suppliers,
    tg_id: int,
    selection_status: str | None,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id
    )
    if selection_status is not None:
        db_session.add(RequestPriceSelection(
            request_id=request.id,
            status=selection_status,
            selection_version=1,
            selected_supplier_id=seed_suppliers[0].id,
            purchase_unit_price=Decimal("85000.00"),
            client_unit_price=Decimal("92500.00"),
        ))
    # A published selection for another request must not populate this context.
    other = await make_request(db_session, employee_id=seed_employee.id)
    db_session.add(RequestPriceSelection(
        request_id=other.id,
        status="published",
        selection_version=99,
        selected_supplier_id=seed_suppliers[1].id,
        purchase_unit_price=Decimal("95000.00"),
        client_unit_price=Decimal("99500.00"),
    ))
    await db_session.flush()
    await _login(miniapp_client, tg_id)
    response = await miniapp_client.get(f"/miniapp/requests/{request.id}")
    assert response.status_code == 200, response.text
    assert response.json()["purchase_context"] == {
        "supplier_id": None,
        "supplier_name": None,
        "purchase_unit_price": None,
        "purchased_qty": 1,
    }


@pytest.mark.parametrize("tg_id", [EMPLOYEE_TG_ID, OWNER_TG_ID])
@pytest.mark.parametrize(
    ("has_supplier", "purchase_price"),
    [(False, None), (False, "1234567890.01"), (True, None), (True, "0.00")],
)
async def test_detail_purchase_context_preserves_nullable_snapshot(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_suppliers,
    monkeypatch: pytest.MonkeyPatch,
    tg_id: int,
    has_supplier: bool,
    purchase_price: str | None,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    request.normalized_json = {"model": "iPhone 17", "qty": 9}
    quote = await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id, qty=12
    )
    supplier_id = seed_suppliers[0].id if has_supplier else None
    db_session.add(RequestPriceSelection(
        request_id=request.id,
        status="published",
        selection_version=1,
        selected_supplier_id=supplier_id,
        selected_quote_id=quote.id,
        purchase_unit_price=Decimal(purchase_price) if purchase_price is not None else None,
        client_unit_price=Decimal("92500.00"),
        requested_qty=6,
    ))
    await db_session.flush()
    gets = spy_through(monkeypatch, db_session, "get")
    await _login(miniapp_client, tg_id)
    response = await miniapp_client.get(f"/miniapp/requests/{request.id}")
    assert response.status_code == 200, response.text
    assert response.json()["purchase_context"] == {
        "supplier_id": supplier_id,
        "supplier_name": seed_suppliers[0].name if has_supplier else None,
        "purchase_unit_price": purchase_price,
        "purchased_qty": 1,
    }
    assert all(
        call["args"][1]
        for call in gets.calls
        if call["args"][0] is Supplier
    ), "Supplier lookup must never receive a null/zero id"


@pytest.mark.parametrize("tg_id", [EMPLOYEE_TG_ID, OWNER_TG_ID])
@pytest.mark.parametrize("price_payload", [{}, {"final_price": None}])
async def test_deal_requires_explicit_final_price_even_with_published_context(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_suppliers,
    monkeypatch: pytest.MonkeyPatch,
    tg_id: int,
    price_payload: dict,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    request_id = request.id
    db_session.add(RequestPriceSelection(
        request_id=request_id,
        status="published",
        selection_version=1,
        selected_supplier_id=seed_suppliers[0].id,
        purchase_unit_price=Decimal("85000.00"),
        client_unit_price=Decimal("92500.00"),
    ))
    await db_session.commit()
    confirmation = Spy().install(monkeypatch, routes, "confirm_purchase_for_request")
    await _login(miniapp_client, tg_id)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request_id}/deal", json=price_payload
    )
    assert response.status_code == 409, response.text
    assert confirmation.calls == []
    assert await db_session.scalar(select(Deal.id).where(Deal.request_id == request_id)) is None
    assert (await db_session.get(Request, request_id)).status == RequestStatus.priced


async def test_employee_cannot_see_foreign_request(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_suppliers,
) -> None:
    other_employee = Employee(telegram_id=100100102, name="Other Employee", active=True)
    db_session.add(other_employee)
    await db_session.flush()
    other = await make_request(db_session, employee_id=other_employee.id)
    db_session.add(RequestPriceSelection(
        request_id=other.id,
        status="published",
        selection_version=1,
        selected_supplier_id=seed_suppliers[0].id,
        purchase_unit_price=Decimal("85731.25"),
        client_unit_price=Decimal("92500.00"),
    ))
    await db_session.flush()
    await _login(miniapp_client)
    response = await miniapp_client.get(f"/miniapp/requests/{other.id}")
    assert response.status_code == 404
    assert set(response.json()) == {"detail"}
    assert "85731.25" not in response.text
    assert seed_suppliers[0].name not in response.text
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


async def test_create_commits_after_service_flush_and_replays_key(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_client_group,
    monkeypatch,
):
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    seen = []

    async def create(session, **kwargs):
        assert caller_owns_transaction.get() is True
        row = await make_request(session, employee_id=kwargs["employee_id"])
        seen.append(row.id)
        # Reproduce create_request's intermediate commit_or_flush and final flush.
        await commit_or_flush(session)
        row.price_state = RequestPriceState.published
        session.add(
            TelegramOutbox(
                dedupe_key=f"test-create:{row.id}",
                request_id=row.id,
                chat_id=kwargs["group_chat_id"],
                kind="client_price",
                text="price",
                status="pending",
            )
        )
        await session.flush()
        return SimpleNamespace(requests=[row], sent_count=0)

    monkeypatch.setattr(routes, "create_request", create)
    commits = spy_through(monkeypatch, db_session, "commit")
    await _login(miniapp_client)
    body = {"source_text": "iPhone 17 256GB", "idempotency_key": "stable-submit"}
    first = await miniapp_client.post("/miniapp/requests", json=body)
    assert first.status_code == 200, first.text
    assert len(commits.calls) == 1  # no early service commit
    assert caller_owns_transaction.get() is False
    second = await miniapp_client.post("/miniapp/requests", json=body)
    assert second.json() == first.json()
    assert len(seen) == 1
    assert first.json()["request_id"] == seen[0]
    assert first.json()["items"][0]["price_state"] == "published"
    assert (
        await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 1
    )
    conflict = await miniapp_client.post(
        "/miniapp/requests",
        json={**body, "source_text": "other product"},
    )
    assert conflict.status_code == 409
    assert caller_owns_transaction.get() is False


async def test_failed_create_rolls_back_request_outbox_and_key(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_client_group,
    monkeypatch,
):
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await db_session.commit()  # fixture data and assignment survive the operation rollback
    seen = []

    async def fail(session, **kwargs):
        row = await make_request(session, employee_id=kwargs["employee_id"])
        seen.append(row.id)
        await commit_or_flush(session)
        session.add(
            TelegramOutbox(
                dedupe_key=f"test-fail:{row.id}",
                request_id=row.id,
                chat_id=kwargs["group_chat_id"],
                kind="client_price",
                text="price",
                status="pending",
            )
        )
        await session.flush()
        raise RuntimeError("injected before final commit")

    monkeypatch.setattr(routes, "create_request", fail)
    await _login(miniapp_client)
    with pytest.raises(RuntimeError, match="injected"):
        await miniapp_client.post(
            "/miniapp/requests",
            json={
                "source_text": "one product",
                "idempotency_key": "failed-submit",
            },
        )
    assert not caller_owns_transaction.get()
    assert await db_session.get(Request, seen[0]) is None
    assert (
        await db_session.scalar(select(func.count()).select_from(MiniAppSubmission))
        == 0
    )
    assert (
        await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
    )

    async def succeed(session, **kwargs):
        row = await make_request(session, employee_id=kwargs["employee_id"])
        return SimpleNamespace(requests=[row], sent_count=0)

    monkeypatch.setattr(routes, "create_request", succeed)
    retry = await miniapp_client.post("/miniapp/requests", json={
        "source_text": "one product", "idempotency_key": "failed-submit",
    })
    assert retry.status_code == 200, retry.text
    assert retry.json()["request_id"] != seen[0]


async def test_create_checks_employee_and_group(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_owner,
    seed_client_group,
):
    other = Employee(telegram_id=910100101, name="Other", active=True)
    inactive = Employee(telegram_id=910100102, name="Inactive", active=False)
    group = ClientGroup(chat_id=-1910100101, active=False)
    db_session.add_all([other, inactive, group])
    await db_session.commit()
    other_id, inactive_id = other.id, inactive.id
    unassigned_chat_id = seed_client_group.chat_id
    await _login(miniapp_client)
    response = await miniapp_client.post(
        "/miniapp/requests",
        json={
            "source_text": "one product",
            "employee_id": other_id,
        },
    )
    assert response.status_code == 403
    for chat_id in (unassigned_chat_id, -1910100101, -1910100102):
        response = await miniapp_client.post(
            "/miniapp/requests",
            json={
                "source_text": "one product",
                "group_chat_id": chat_id,
            },
        )
        assert response.status_code == 403
    await _login(miniapp_client, OWNER_TG_ID)
    for employee_id in (None, inactive_id):
        response = await miniapp_client.post(
            "/miniapp/requests",
            json={
                "source_text": "one product",
                "employee_id": employee_id,
            },
        )
        assert response.status_code == 403


async def test_create_accepts_other_explicitly_assigned_active_group(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_client_group,
    monkeypatch,
):
    group = ClientGroup(chat_id=-1910100103, active=True)
    db_session.add(group)
    await db_session.flush()
    await assign_group(db_session, seed_employee.id, group.id)
    spy = Spy(SimpleNamespace(requests=[], sent_count=0)).install(
        monkeypatch, routes, "create_request"
    )
    await _login(miniapp_client)
    response = await miniapp_client.post(
        "/miniapp/requests",
        json={
            "source_text": "one product",
            "group_chat_id": group.chat_id,
        },
    )
    assert response.status_code == 200, response.text
    assert spy.calls[0]["kwargs"]["group_chat_id"] == group.chat_id


async def test_lookup_commits_publication_and_rejects_closed(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    monkeypatch,
):
    from app.services import first_price_publication_service as publication

    request = await make_request(db_session, employee_id=seed_employee.id)
    request_id = request.id

    async def publish(session, row):
        assert caller_owns_transaction.get()
        row.price_state = RequestPriceState.published
        session.add(
            TelegramOutbox(
                dedupe_key=f"test-lookup:{row.id}",
                request_id=row.id,
                chat_id=row.group_chat_id,
                kind="client_price",
                text="price",
                status="pending",
            )
        )
        await session.flush()
        return True

    monkeypatch.setattr(publication, "publish_price_list_price_safe", publish)
    commits = spy_through(monkeypatch, db_session, "commit")
    await _login(miniapp_client)
    response = await miniapp_client.post(f"/miniapp/requests/{request_id}/lookup")
    assert response.status_code == 200
    assert len(commits.calls) == 1
    assert not caller_owns_transaction.get()
    request.status = RequestStatus.closed
    await db_session.commit()
    response = await miniapp_client.post(f"/miniapp/requests/{request_id}/lookup")
    assert response.status_code == 409
    assert (
        await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 1
    )


async def test_cancel_enqueues_once_without_direct_send(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    mock_telegram,
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    request_id = request.id
    await _login(miniapp_client)
    first = await miniapp_client.post(f"/miniapp/requests/{request_id}/cancel")
    assert first.status_code == 200
    second = await miniapp_client.post(f"/miniapp/requests/{request_id}/cancel")
    assert second.status_code == 409
    assert mock_telegram.sent == []
    rows = list(await db_session.scalars(select(TelegramOutbox)))
    assert len(rows) == 1
    assert rows[0].text == first.json()["bot_text"]
    assert rows[0].chat_id == -1001234567890


async def test_cancel_closed_never_notifies(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
):
    request = await make_request(
        db_session, employee_id=seed_employee.id, status=RequestStatus.closed
    )
    await _login(miniapp_client)
    response = await miniapp_client.post(f"/miniapp/requests/{request.id}/cancel")
    assert response.status_code == 409
    assert (
        await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
    )


async def test_owner_purchase_records_real_actor_and_snapshots(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_owner,
    seed_suppliers,
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    request.requested_qty = 4
    quote = await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id
    )
    selection = RequestPriceSelection(
        request_id=request.id,
        status="published",
        selection_version=1,
        selected_supplier_id=seed_suppliers[0].id,
        selected_quote_id=quote.id,
        purchase_unit_price=Decimal("85000"),
        client_unit_price=Decimal("92500"),
    )
    db_session.add(selection)
    await db_session.flush()
    await _login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/deal",
        json={
            "final_price": "84000.25",
            "purchased_qty": 2,
            "override_reason": "actual invoice",
        },
    )
    assert response.status_code == 200, response.text
    deal = response.json()["deal"]
    assert Decimal(deal["final_price"]) == Decimal("84000.25")
    assert Decimal(deal["client_unit_price"]) == Decimal("92500")
    assert deal["purchased_qty"] == 2
    assert deal["selection_id"] == selection.id
    assert deal["source_quote_id"] == quote.id
    assert deal["recorded_by_employee_id"] == seed_employee.id
    assert deal["override_reason"] == "actual invoice"
    audit = await db_session.scalar(
        select(AdminAuditLog).where(AdminAuditLog.action == "confirm_purchase")
    )
    assert audit.actor_telegram_id == OWNER_TG_ID


@pytest.mark.parametrize("tg_id", [EMPLOYEE_TG_ID, OWNER_TG_ID])
@pytest.mark.parametrize("outcome", ["no_better", "below_purchase", "published"])
async def test_cheaper_returns_outcome_and_private_staff_outbox(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_owner,
    monkeypatch,
    mock_telegram,
    tg_id,
    outcome,
):
    from app.services import channel_sku_price_service

    request = await make_request(db_session, employee_id=seed_employee.id)

    async def publish(session, **kwargs):
        assert caller_owns_transaction.get()
        assert kwargs["actor_telegram_id"] == tg_id
        assert kwargs["actor_employee_id"] == (
            seed_employee.id if tg_id == EMPLOYEE_TG_ID else None
        )
        if outcome == "below_purchase":
            for recipient in (EMPLOYEE_TG_ID, OWNER_TG_ID):
                await kwargs["telegram"].send_message(
                    request.group_chat_id,
                    "internal purchase price",
                    ephemeral_message_parameters={"receiver_user_id": recipient},
                )
        return outcome

    monkeypatch.setattr(
        channel_sku_price_service, "publish_cheaper_channel_price", publish
    )
    commits = spy_through(monkeypatch, db_session, "commit")
    await _login(miniapp_client, tg_id)
    response = await miniapp_client.post(f"/miniapp/requests/{request.id}/cheaper")
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == outcome
    assert len(commits.calls) == 1
    assert not caller_owns_transaction.get()
    rows = list(await db_session.scalars(select(TelegramOutbox)))
    assert len(rows) == (2 if outcome == "below_purchase" else 1)
    assert {row.chat_id for row in rows} == {tg_id}
    assert mock_telegram.sent == []


async def test_list_filter_pagination_and_default_open(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
):
    for index in range(3):
        await make_request(
            db_session, employee_id=seed_employee.id, source_text=f"needle {index}"
        )
    closed = await make_request(
        db_session,
        employee_id=seed_employee.id,
        source_text="needle closed",
        status=RequestStatus.closed,
    )
    await _login(miniapp_client)
    response = await miniapp_client.get("/miniapp/requests?q=needle&limit=2")
    assert response.status_code == 200
    assert response.json()["has_more"] is True
    assert len(response.json()["items"]) == 2
    next_page = await miniapp_client.get("/miniapp/requests?q=needle&limit=2&offset=2")
    assert next_page.json()["has_more"] is False
    assert len(next_page.json()["items"]) == 1
    assert not (
        {row["id"] for row in next_page.json()["items"]}
        & {row["id"] for row in response.json()["items"]}
    )
    filtered = await miniapp_client.get("/miniapp/requests?status=closed&q=needle")
    assert [row["id"] for row in filtered.json()["items"]] == [closed.id]
    bad = await miniapp_client.get("/miniapp/requests?status=unknown")
    assert bad.status_code == 422


async def test_batch_create_replay_preview_confirm_and_fresh_version_rejected(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_client_group,
    monkeypatch,
):
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "false")
    get_settings.cache_clear()
    from app.services import batch_request_service, supplier_rfq_batch_service

    async def parsed(session, line):
        return batch_request_service.ParsedBatchLine(
            line_no=line.line_no,
            source_text=line.source_text,
            normalized_json={"model": "iPhone 17", "qty": 1, "confidence": 0.9},
            canonical_sku_key="v1|apple|iphone|17|256|black|*|*",
            needs_review=False,
        )

    monkeypatch.setattr(batch_request_service, "parse_batch_line_record", parsed)
    rfq = Spy(0).install(
        monkeypatch, supplier_rfq_batch_service, "send_grouped_rfq_for_batch"
    )
    await _login(miniapp_client)
    body = {
        "source_text": "iPhone 17 256GB Black\niPhone 17 256GB Black",
        "idempotency_key": "batch-key",
    }
    response = await miniapp_client.post("/miniapp/requests", json=body)
    assert response.status_code == 200, response.text
    batch_id, version = response.json()["batch_id"], response.json()["version"]
    repeated = await miniapp_client.post("/miniapp/requests", json=body)
    assert repeated.json() == response.json()
    listing = await miniapp_client.get("/miniapp/requests/batches?limit=1&offset=0")
    assert listing.status_code == 200, listing.text
    assert listing.json()["items"][0]["id"] == batch_id
    detail = await miniapp_client.get(f"/miniapp/requests/batches/{batch_id}")
    assert detail.json()["stats"] == {
        "recognized": 2,
        "needs_review": 0,
        "duplicates": 1,
    }
    assert all(row["needs_review"] is False for row in detail.json()["items"])
    confirmed = await miniapp_client.post(
        f"/miniapp/requests/batches/{batch_id}/confirm", json={"version": version}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["batch"]["status"] == "awaiting_quotes"
    assert "bot_text" in confirmed.json()
    assert len(rfq.calls) == 1
    repeated_confirm = await miniapp_client.post(
        f"/miniapp/requests/batches/{batch_id}/confirm",
        json={"version": confirmed.json()["batch"]["version"]},
    )
    assert repeated_confirm.status_code == 409
    assert len(rfq.calls) == 1


async def test_batch_access_and_cancel_version(
    miniapp_client,  # noqa: F811
    db_session,
    seed_employee,
    seed_owner,
):
    other = Employee(telegram_id=910100104, name="Other", active=True)
    db_session.add(other)
    await db_session.flush()
    batch = RequestBatch(
        group_chat_id=-1001234567890,
        employee_id=other.id,
        source_text="draft",
        status=RequestBatchStatus.awaiting_confirmation,
        items_total=1,
    )
    db_session.add(batch)
    await db_session.flush()
    request = await make_request(db_session, employee_id=other.id)
    request.batch_id = batch.id
    await db_session.commit()
    batch_id, version, request_id = batch.id, batch.version, request.id
    await _login(miniapp_client)
    assert (
        await miniapp_client.get(f"/miniapp/requests/batches/{batch_id}")
    ).status_code == 404
    assert (
        await miniapp_client.post(
            f"/miniapp/requests/batches/{batch_id}/cancel", json={"version": version}
        )
    ).status_code == 404
    await _login(miniapp_client, OWNER_TG_ID)
    assert (
        await miniapp_client.get(f"/miniapp/requests/batches/{batch_id}")
    ).status_code == 200
    stale = await miniapp_client.post(
        f"/miniapp/requests/batches/{batch_id}/cancel", json={"version": version + 1}
    )
    assert stale.status_code == 409
    response = await miniapp_client.post(
        f"/miniapp/requests/batches/{batch_id}/cancel", json={"version": version}
    )
    assert response.status_code == 200, response.text
    assert response.json()["batch"]["status"] == "cancelled"
    assert response.json()["batch"]["version"] == version + 1
    assert (await db_session.get(Request, request_id)).status == RequestStatus.cancelled


async def test_parallel_submission_is_one_committed_request(
    engine, monkeypatch, mock_telegram
):
    """Independent PostgreSQL transactions, not two tasks sharing a fixture session."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    identity = int(uuid4().hex[:12], 16)
    key = uuid4().hex
    employee_id = None
    request_ids = []
    calls = []

    async def create(session, **kwargs):
        calls.append(1)
        row = await make_request(
            session, employee_id=kwargs["employee_id"], group_chat_id=-identity
        )
        request_ids.append(row.id)
        await commit_or_flush(session)
        row.price_state = RequestPriceState.unresolved
        await session.flush()
        return SimpleNamespace(requests=[row], sent_count=0)

    monkeypatch.setattr(routes, "create_request", create)
    try:
        async with factory() as seed:
            employee = Employee(
                telegram_id=identity, name="Concurrent MiniApp", active=True
            )
            group = ClientGroup(chat_id=-identity, active=True)
            seed.add_all([employee, group])
            await seed.flush()
            await assign_group(seed, employee.id, group.id)
            await seed.commit()
            employee_id = employee.id
        principal = Principal(
            tg_id=identity, role="employee", employee_id=employee_id, name="Test"
        )
        payload = RequestCreateIn(
            source_text="one product", group_chat_id=-identity, idempotency_key=key
        )

        async def submit():
            async with factory() as session:
                return await routes.create_request_route(
                    payload, principal, session, mock_telegram
                )

        first, second = await asyncio.wait_for(
            asyncio.gather(submit(), submit()), timeout=15
        )
        assert first == second
        assert len(calls) == 1
        async with factory() as verify:
            saved = await verify.get(Request, first["request_id"])
            assert saved.price_state == "unresolved"
            assert (
                await verify.scalar(
                    select(func.count())
                    .select_from(MiniAppSubmission)
                    .where(
                        MiniAppSubmission.actor_telegram_id == identity,
                    )
                )
                == 1
            )
    finally:
        async with factory() as cleanup:
            await cleanup.execute(
                delete(MiniAppSubmission).where(
                    MiniAppSubmission.actor_telegram_id == identity
                )
            )
            if request_ids:
                await cleanup.execute(
                    delete(Request).where(Request.id.in_(request_ids))
                )
            if employee_id is not None:
                await cleanup.execute(
                    delete(Employee).where(Employee.id == employee_id)
                )
            await cleanup.execute(
                delete(ClientGroup).where(ClientGroup.chat_id == -identity)
            )
            await cleanup.commit()
