"""Setprice rollback and close races across real, independent DB transactions."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import String, cast, delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.miniapp.routes.requests as routes
from app.config import get_settings
from app.db.models import (
    AdminAuditLog,
    Deal,
    Employee,
    Quote,
    QuoteSource,
    Request,
    RequestStatus,
    Supplier,
)
from app.db.unit_of_work import caller_owns_transaction, commit_or_flush
from app.miniapp.principal import Principal
from app.miniapp.schemas import DealIn, SetPriceIn
from tests.miniapp_support import make_quote, make_request, spy_through


@pytest_asyncio.fixture
async def price_case(engine, monkeypatch):
    """Committed setup; fixture SAVEPOINTs cannot prove visibility across sessions."""
    monkeypatch.setenv("AUTO_PUBLISH_FIRST_VALID_PRICE", "false")
    get_settings.cache_clear()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    identity = int(uuid4().hex[:12], 16)
    async with factory() as seed:
        employee = Employee(telegram_id=identity, name="Atomic MiniApp", active=True)
        supplier = Supplier(name="Atomic supplier", active=True, dm_ok=False)
        seed.add_all([employee, supplier])
        await seed.flush()
        request = await make_request(
            seed,
            employee_id=employee.id,
            group_chat_id=-identity,
            status=RequestStatus.open,
            canonical_sku_key=None,
        )
        await seed.commit()
        employee_id, supplier_id, request_id = employee.id, supplier.id, request.id
    principal = Principal(
        tg_id=identity, role="employee", employee_id=employee_id, name="Atomic MiniApp"
    )
    try:
        yield factory, request_id, supplier_id, principal
    finally:
        async with factory() as cleanup:
            await cleanup.execute(
                delete(AdminAuditLog).where(
                    AdminAuditLog.entity_type == "deal",
                    AdminAuditLog.entity_id.in_(
                        select(cast(Deal.id, String)).where(Deal.request_id == request_id)
                    ),
                )
            )
            await cleanup.execute(delete(Deal).where(Deal.request_id == request_id))
            await cleanup.execute(delete(Quote).where(Quote.request_id == request_id))
            await cleanup.execute(delete(Request).where(Request.id == request_id))
            await cleanup.execute(delete(Supplier).where(Supplier.id == supplier_id))
            await cleanup.execute(delete(Employee).where(Employee.id == employee_id))
            await cleanup.commit()


@pytest.mark.parametrize("existing_quote", [False, True], ids=["insert", "update"])
async def test_setprice_failure_after_upsert_rolls_back_quote_and_request(
    price_case, monkeypatch, existing_quote
):
    factory, request_id, supplier_id, principal = price_case
    if existing_quote:
        async with factory() as seed:
            await make_quote(
                seed,
                request_id=request_id,
                supplier_id=supplier_id,
                price=Decimal("81000.25"),
            )
            await seed.commit()
    original_upsert = routes.upsert_quote

    async def fail_after_upsert(session, *args, **kwargs):
        assert caller_owns_transaction.get() is True
        quote = await original_upsert(session, *args, **kwargs)
        assert quote.price_initial == Decimal("85000.50")
        assert (await session.get(Request, request_id)).status == RequestStatus.priced
        # Even a nested service commit boundary must only flush inside the route.
        await commit_or_flush(session)
        raise RuntimeError("injected after upsert")

    monkeypatch.setattr(routes, "upsert_quote", fail_after_upsert)
    async with factory() as operation:
        commits = spy_through(monkeypatch, operation, "commit")
        rollbacks = spy_through(monkeypatch, operation, "rollback")
        with pytest.raises(RuntimeError, match="injected after upsert"):
            await routes.set_price(
                request_id,
                SetPriceIn(price="85000.50", supplier_id=supplier_id, qty=3),
                principal,
                operation,
            )
        assert caller_owns_transaction.get() is False
        assert commits.calls == []
        assert len(rollbacks.calls) == 1
        # An outer caller cannot accidentally persist any failed-operation state.
        await operation.commit()

    async with factory() as verify:
        saved = await verify.get(Request, request_id)
        assert saved.status == RequestStatus.open
        assert saved.price_state is None
        quote = await verify.scalar(select(Quote).where(Quote.request_id == request_id))
        if existing_quote:
            assert quote.price_initial == Decimal("81000.25")
            assert quote.qty == 1
            assert quote.source == QuoteSource.llm
            assert quote.price_final is None
        else:
            assert quote is None


async def test_concurrent_close_prevents_setprice_after_waiting_for_lock(
    price_case, monkeypatch
):
    from app.services import first_price_publication_service as publication

    factory, request_id, supplier_id, principal = price_case
    close_flushed = asyncio.Event()
    price_waiting = asyncio.Event()
    release_close = asyncio.Event()
    original_confirm = routes.confirm_purchase_for_request
    original_lock = publication.lock_price_selection
    original_upsert = spy_through(monkeypatch, routes, "upsert_quote")

    async def hold_close(session, **kwargs):
        assert caller_owns_transaction.get() is True
        deal = await original_confirm(session, **kwargs)
        close_flushed.set()
        await release_close.wait()
        return deal

    monkeypatch.setattr(routes, "confirm_purchase_for_request", hold_close)
    async with factory() as close_session, factory() as price_session:
        async def observe_lock(session, locked_id):
            if session is price_session:
                # load_request_for_principal already saw the pre-close row. The
                # route must re-read it AFTER acquiring the held publication lock.
                stale = await session.get(Request, locked_id)
                assert stale.status == RequestStatus.open
                price_waiting.set()
            await original_lock(session, locked_id)

        monkeypatch.setattr(publication, "lock_price_selection", observe_lock)
        close_commits = spy_through(monkeypatch, close_session, "commit")
        price_commits = spy_through(monkeypatch, price_session, "commit")
        tasks = []
        try:
            close_task = asyncio.create_task(routes.close_deal(
                request_id,
                DealIn(supplier_id=supplier_id, final_price="84000.25"),
                principal,
                close_session,
            ))
            tasks.append(close_task)
            await asyncio.wait_for(close_flushed.wait(), timeout=10)
            price_task = asyncio.create_task(routes.set_price(
                request_id,
                SetPriceIn(price="85000.50", supplier_id=supplier_id),
                principal,
                price_session,
            ))
            tasks.append(price_task)
            await asyncio.wait_for(price_waiting.wait(), timeout=10)
            assert not price_task.done()
            release_close.set()
            closed = await asyncio.wait_for(close_task, timeout=10)
            assert closed["deal"]["final_price"] == "84000.25"
            with pytest.raises(HTTPException) as error:
                await asyncio.wait_for(price_task, timeout=10)
            assert error.value.status_code == 409
            assert len(close_commits.calls) == 1
            assert price_commits.calls == []
            assert original_upsert.calls == []
        finally:
            release_close.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async with factory() as verify:
        assert (await verify.get(Request, request_id)).status == RequestStatus.closed
        assert await verify.scalar(select(Quote.id).where(Quote.request_id == request_id)) is None
        deal = (await verify.scalars(select(Deal).where(Deal.request_id == request_id))).one()
        assert deal.chosen_supplier_id == supplier_id
        assert deal.final_price == Decimal("84000.25")
