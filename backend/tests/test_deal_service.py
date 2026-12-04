"""Direct tests for deal lifecycle helpers."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Deal,
    Employee,
    Request,
    RequestPriceSelection,
    RequestStatus,
    Supplier,
)
from app.services.deal_service import (
    DealNoPriceSourceError,
    RequestNotFoundError,
    RequestNotOpenError,
    cancel_request,
    create_deal,
    create_deal_from_selection,
)


@pytest.mark.asyncio
async def test_create_deal_closes_request(
    db_session: AsyncSession,
    seed_suppliers: list[Supplier],
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 17 256GB",
        normalized_json={"model": "iPhone 17"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()
    supplier = seed_suppliers[0]

    deal = await create_deal(
        db_session,
        request_id=request.id,
        supplier_id=supplier.id,
        final_price=Decimal("85000"),
    )

    assert deal.request_id == request.id
    assert deal.chosen_supplier_id == supplier.id
    assert deal.final_price == Decimal("85000")
    await db_session.refresh(request)
    assert request.status == RequestStatus.closed


@pytest.mark.asyncio
async def test_create_deal_request_not_found(
    db_session: AsyncSession,
    seed_suppliers: list[Supplier],
) -> None:
    with pytest.raises(RequestNotFoundError):
        await create_deal(
            db_session,
            request_id=999999,
            supplier_id=seed_suppliers[0].id,
            final_price=Decimal("100"),
        )


@pytest.mark.asyncio
async def test_create_deal_request_closed_rejected(
    db_session: AsyncSession,
    seed_suppliers: list[Supplier],
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone",
        normalized_json={"model": "iPhone"},
        status=RequestStatus.closed,
    )
    db_session.add(request)
    await db_session.flush()

    with pytest.raises(RequestNotOpenError):
        await create_deal(
            db_session,
            request_id=request.id,
            supplier_id=seed_suppliers[0].id,
            final_price=Decimal("100"),
        )


@pytest.mark.asyncio
async def test_create_deal_already_exists(
    db_session: AsyncSession,
    seed_suppliers: list[Supplier],
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone",
        normalized_json={"model": "iPhone"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()

    await create_deal(
        db_session,
        request_id=request.id,
        supplier_id=seed_suppliers[0].id,
        final_price=Decimal("100"),
    )

    with pytest.raises(RequestNotOpenError):
        await create_deal(
            db_session,
            request_id=request.id,
            supplier_id=seed_suppliers[0].id,
            final_price=Decimal("100"),
        )


@pytest.mark.asyncio
async def test_cancel_request(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone",
        normalized_json={"model": "iPhone"},
        status=RequestStatus.open,
    )
    db_session.add(request)
    await db_session.flush()

    cancelled = await cancel_request(db_session, request_id=request.id)
    assert cancelled.status == RequestStatus.cancelled


async def _seed_published_selection(
    db_session: AsyncSession,
    request_id: int,
    *,
    supplier_id: int | None = None,
    client_price: str | None = "100500.00",
    purchase_price: str | None = "100000.00",
) -> RequestPriceSelection:
    selection = RequestPriceSelection(
        request_id=request_id,
        canonical_sku_key="iphone|15|256gb|black|*",
        status="published",
        selected_supplier_id=supplier_id,
        purchase_unit_price=Decimal(purchase_price) if purchase_price else None,
        client_unit_price=Decimal(client_price) if client_price else None,
        selection_version=1,
    )
    db_session.add(selection)
    await db_session.flush()
    return selection


@pytest.mark.asyncio
async def test_create_deal_without_supplier_from_published_selection(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        normalized_json={"model": "iPhone 15"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()
    selection = await _seed_published_selection(
        db_session, request.id, supplier_id=None
    )

    deal = await create_deal_from_selection(db_session, request_id=request.id)

    assert deal.chosen_supplier_id is None
    assert deal.selection_id == selection.id
    assert deal.final_price == Decimal("100000.00")
    assert deal.client_unit_price == Decimal("100500.00")
    assert deal.purchased_qty == 1
    assert deal.recorded_by_employee_id == seed_employee.id
    await db_session.refresh(request)
    assert request.status == RequestStatus.closed


@pytest.mark.asyncio
async def test_create_deal_from_selection_uses_explicit_price(
    db_session: AsyncSession,
    seed_employee: Employee,
    seed_suppliers: list[Supplier],
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        normalized_json={"model": "iPhone 15"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()
    await _seed_published_selection(
        db_session, request.id, supplier_id=seed_suppliers[0].id
    )

    deal = await create_deal_from_selection(
        db_session, request_id=request.id, final_price=Decimal("99000")
    )

    assert deal.chosen_supplier_id == seed_suppliers[0].id
    assert deal.final_price == Decimal("99000")


@pytest.mark.asyncio
async def test_create_deal_from_selection_falls_back_to_purchase_price(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        normalized_json={"model": "iPhone 15"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()
    await _seed_published_selection(db_session, request.id, client_price=None)

    deal = await create_deal_from_selection(db_session, request_id=request.id)

    assert deal.final_price == Decimal("100000.00")


@pytest.mark.asyncio
async def test_create_deal_from_selection_without_source(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        normalized_json={"model": "iPhone 15"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()

    with pytest.raises(DealNoPriceSourceError):
        await create_deal_from_selection(db_session, request_id=request.id)
    await db_session.refresh(request)
    assert request.status == RequestStatus.priced


@pytest.mark.asyncio
async def test_create_deal_from_selection_idempotent(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        normalized_json={"model": "iPhone 15"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()
    await _seed_published_selection(db_session, request.id)

    await create_deal_from_selection(db_session, request_id=request.id)

    # Заявка закрыта: статус проверяется раньше поиска существующей сделки.
    with pytest.raises(RequestNotOpenError):
        await create_deal_from_selection(db_session, request_id=request.id)
    deals = (
        (await db_session.scalars(select(Deal).where(Deal.request_id == request.id))).all()
    )
    assert len(deals) == 1


@pytest.mark.asyncio
async def test_home_deal_price_only_without_supplier(
    db_session: AsyncSession,
    seed_employee: Employee,
) -> None:
    from app.handlers.employee_home import _apply_price_text
    from tests.conftest import MockTelegramClient

    request = Request(
        group_chat_id=-100123,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        normalized_json={"model": "iPhone 15"},
        status=RequestStatus.priced,
    )
    db_session.add(request)
    await db_session.flush()
    await _seed_published_selection(db_session, request.id, supplier_id=None)
    telegram = MockTelegramClient()

    await _apply_price_text(
        db_session,
        text="99000",
        payload={"request_id": request.id, "kind": "req_deal", "employee_id": seed_employee.id},
        chat_id=seed_employee.telegram_id,
        employee_id=seed_employee.id,
        is_private_chat=True,
        telegram=telegram,
    )

    deal = await db_session.scalar(select(Deal).where(Deal.request_id == request.id))
    assert deal is not None
    assert deal.chosen_supplier_id is None
    assert deal.final_price == Decimal("99000")
