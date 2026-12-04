"""Deal creation and request cancellation (TECH DOC §9.3.1, §11)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Deal, DealOutcome, Request, RequestStatus, Supplier


class RequestNotFoundError(Exception):
    """Request id does not exist."""


class SupplierNotFoundError(Exception):
    """Supplier id does not exist."""


class RequestNotOpenError(Exception):
    """Request is closed or cancelled — operation not allowed."""


class DealAlreadyExistsError(Exception):
    """Deal already recorded for this request."""


class DealNoPriceSourceError(Exception):
    """Нет опубликованной выборки цены (прайс/котировка) — сделку не из чего создать."""


async def create_deal(
    session: AsyncSession,
    *,
    request_id: int,
    supplier_id: int | None,
    final_price: Decimal,
) -> Deal:
    """
    Record won deal and close request.

    Raises:
        RequestNotFoundError, SupplierNotFoundError, RequestNotOpenError,
        DealAlreadyExistsError
    """
    request = await session.scalar(
        select(Request).where(Request.id == request_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise RequestNotFoundError(request_id)

    if supplier_id is not None:
        supplier = await session.get(Supplier, supplier_id)
        if supplier is None or not supplier.active:
            raise SupplierNotFoundError(supplier_id)

    if request.status in (RequestStatus.closed, RequestStatus.cancelled):
        raise RequestNotOpenError(request_id)

    existing = await session.execute(
        select(Deal.id).where(Deal.request_id == request_id).limit(1)
    )
    if existing.scalar_one_or_none() is not None:
        raise DealAlreadyExistsError(request_id)

    deal = Deal(
        request_id=request_id,
        chosen_supplier_id=supplier_id,
        final_price=final_price,
        outcome=DealOutcome.won,
        closed_at=datetime.now(UTC),
    )
    session.add(deal)
    request.status = RequestStatus.closed
    await session.flush()
    return deal


async def create_deal_from_selection(
    session: AsyncSession,
    *,
    request_id: int,
    final_price: Decimal | None = None,
) -> Deal:
    """
    Record won deal from the published price source (price list / quote).

    Supplier is taken from the latest published ``RequestPriceSelection``;
    ``final_price`` defaults to the purchase unit price, never the client price.

    Raises:
        RequestNotFoundError, RequestNotOpenError, DealAlreadyExistsError,
        DealNoPriceSourceError
    """
    from app.db.models import RequestPriceSelection

    request = await session.scalar(
        select(Request).where(Request.id == request_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise RequestNotFoundError(request_id)
    if request.status in (RequestStatus.closed, RequestStatus.cancelled):
        raise RequestNotOpenError(request_id)

    existing = await session.execute(
        select(Deal.id).where(Deal.request_id == request_id).limit(1)
    )
    if existing.scalar_one_or_none() is not None:
        raise DealAlreadyExistsError(request_id)

    selection = await session.scalar(
        select(RequestPriceSelection)
        .where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == "published",
        )
        .order_by(RequestPriceSelection.id.desc())
        .limit(1)
    )
    if selection is None:
        raise DealNoPriceSourceError(request_id)

    price = final_price if final_price is not None else selection.purchase_unit_price
    if price is None:
        raise DealNoPriceSourceError(request_id)
    deal = Deal(
        request_id=request_id,
        chosen_supplier_id=selection.selected_supplier_id,
        final_price=price,
        outcome=DealOutcome.won,
        closed_at=datetime.now(UTC),
        selection_id=selection.id,
        source_quote_id=selection.selected_quote_id,
        purchased_qty=request.requested_qty or selection.requested_qty or 1,
        client_unit_price=selection.client_unit_price,
        recorded_by_employee_id=request.employee_id,
    )
    session.add(deal)
    request.status = RequestStatus.closed
    await session.flush()
    return deal


async def cancel_request(session: AsyncSession, *, request_id: int) -> Request:
    """
    Cancel request.

    Raises:
        RequestNotFoundError, RequestNotOpenError
    """
    request = await session.scalar(
        select(Request).where(Request.id == request_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise RequestNotFoundError(request_id)

    if request.status in (RequestStatus.closed, RequestStatus.cancelled):
        raise RequestNotOpenError(request_id)

    request.status = RequestStatus.cancelled
    await session.flush()
    return request
