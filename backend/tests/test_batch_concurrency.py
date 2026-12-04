from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    PriceSelectionStatus,
    Quote,
    QuoteSource,
    Request,
    RequestBatch,
    RequestBatchStatus,
    RequestPriceSelection,
    RequestPriceState,
    RequestStatus,
    Supplier,
)
from app.services.best_quote_service import select_best_quote_for_request
from app.services.client_publication_service import publish_batch_to_client
from tests.conftest import MockTelegramClient


@pytest.mark.asyncio
async def test_two_quotes_one_deterministic_winner(
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers: list[Supplier],
    seed_markup_rules,
) -> None:
    request = Request(
        group_chat_id=-1001,
        employee_id=seed_employee.id,
        source_text="17 Air 256GB Black",
        status=RequestStatus.awaiting_answers,
        canonical_sku_key="v1|apple|iphone|17-air|256|black|*|*",
        requested_qty=1,
        normalized_json={"model": "17 Air", "qty": 1},
    )
    db_session.add(request)
    await db_session.flush()
    db_session.add(
        Quote(
            request_id=request.id,
            supplier_id=seed_suppliers[0].id,
            price_initial=Decimal("93000"),
            source=QuoteSource.regex,
            confidence=0.9,
            available=True,
        )
    )
    db_session.add(
        Quote(
            request_id=request.id,
            supplier_id=seed_suppliers[1].id,
            price_initial=Decimal("91000"),
            source=QuoteSource.regex,
            confidence=0.9,
            available=True,
        )
    )
    await db_session.flush()
    first = await select_best_quote_for_request(db_session, request.id)
    second = await select_best_quote_for_request(db_session, request.id)
    assert first.selected_quote_id == second.selected_quote_id
    assert first.purchase_unit_price == Decimal("91000")


@pytest.mark.asyncio
async def test_double_publish_one_client_message(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    seed_suppliers: list[Supplier],
    seed_markup_rules,
) -> None:
    batch = RequestBatch(
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="14 128GB Yellow",
        status=RequestBatchStatus.ready.value,
        items_total=1,
    )
    db_session.add(batch)
    await db_session.flush()
    request = Request(
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        batch_id=batch.id,
        line_no=1,
        source_text="14 128GB Yellow",
        status=RequestStatus.priced,
        requested_qty=1,
        price_state=RequestPriceState.finalized.value,
        canonical_sku_key="v1|apple|iphone|14|128|yellow|*|*",
        normalized_json={"model": "14", "qty": 1},
    )
    db_session.add(request)
    await db_session.flush()
    quote = Quote(
        request_id=request.id,
        supplier_id=seed_suppliers[0].id,
        price_initial=Decimal("50000"),
        source=QuoteSource.regex,
        confidence=0.95,
        available=True,
        price_final=Decimal("50500"),
    )
    db_session.add(quote)
    await db_session.flush()
    db_session.add(
        RequestPriceSelection(
            request_id=request.id,
            batch_id=batch.id,
            status=PriceSelectionStatus.final.value,
            selected_quote_id=quote.id,
            selected_supplier_id=seed_suppliers[0].id,
            purchase_unit_price=Decimal("50000"),
            client_unit_price=Decimal("50500"),
            requested_qty=1,
            selection_reason="lowest",
            candidate_count=1,
            selection_version=1,
        )
    )
    await db_session.flush()
    await db_session.refresh(batch, attribute_names=["requests"])
    telegram = MockTelegramClient()
    await publish_batch_to_client(db_session, batch=batch, telegram=telegram)
    await publish_batch_to_client(db_session, batch=batch, telegram=telegram)
    assert len(telegram.sent) == 1


async def test_batch_cannot_be_confirmed_again_even_with_current_version(
    db_session,
    seed_employee,
    monkeypatch,
):
    from app.config import get_settings
    from app.db.unit_of_work import caller_owns_transaction
    from app.services import supplier_rfq_batch_service
    from app.services.batch_request_service import (
        BatchNotEditableError,
        BatchVersionConflictError,
        confirm_batch,
    )

    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "false")
    get_settings.cache_clear()
    batch = RequestBatch(
        group_chat_id=-1001,
        employee_id=seed_employee.id,
        source_text="draft",
        status=RequestBatchStatus.awaiting_confirmation,
        items_total=0,
    )
    db_session.add(batch)
    await db_session.flush()
    calls = []

    async def send(*args, **kwargs):
        calls.append(1)
        return 0

    monkeypatch.setattr(supplier_rfq_batch_service, "send_grouped_rfq_for_batch", send)
    token = caller_owns_transaction.set(True)
    try:
        await confirm_batch(
            db_session, batch=batch, expected_version=1, telegram=MockTelegramClient()
        )
        assert batch.version == 2
        with pytest.raises(BatchVersionConflictError):
            await confirm_batch(
                db_session,
                batch=batch,
                expected_version=1,
                telegram=MockTelegramClient(),
            )
        with pytest.raises(BatchNotEditableError):
            await confirm_batch(
                db_session,
                batch=batch,
                expected_version=2,
                telegram=MockTelegramClient(),
            )
    finally:
        caller_owns_transaction.reset(token)
    assert len(calls) == 1


async def test_parallel_batch_confirm_uses_row_lock(engine, monkeypatch):
    import asyncio
    from uuid import uuid4

    from fastapi import HTTPException
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.config import get_settings
    from app.db.models import Employee
    from app.miniapp.principal import Principal
    from app.miniapp.routes.requests import confirm_batch_route
    from app.miniapp.schemas import BatchVersionIn
    from app.services import supplier_rfq_batch_service

    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "false")
    get_settings.cache_clear()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    identity = int(uuid4().hex[:12], 16)
    batch_id = employee_id = None
    calls = []

    async def send(*args, **kwargs):
        calls.append(1)
        return 0

    monkeypatch.setattr(supplier_rfq_batch_service, "send_grouped_rfq_for_batch", send)
    try:
        async with factory() as seed:
            employee = Employee(
                telegram_id=identity, name="Parallel batch", active=True
            )
            seed.add(employee)
            await seed.flush()
            batch = RequestBatch(
                employee_id=employee.id,
                group_chat_id=-identity,
                source_text="draft",
                status=RequestBatchStatus.awaiting_confirmation,
                items_total=0,
            )
            seed.add(batch)
            await seed.commit()
            batch_id, employee_id = batch.id, employee.id
        principal = Principal(
            tg_id=identity, role="employee", employee_id=employee_id, name="Test"
        )

        async def confirm():
            async with factory() as session:
                try:
                    await confirm_batch_route(
                        batch_id,
                        BatchVersionIn(version=1),
                        principal,
                        session,
                        MockTelegramClient(),
                    )
                    return 200
                except HTTPException as exc:
                    return exc.status_code

        results = await asyncio.wait_for(
            asyncio.gather(confirm(), confirm()), timeout=15
        )
        assert sorted(results) == [200, 409]
        assert len(calls) == 1
    finally:
        async with factory() as cleanup:
            if batch_id is not None:
                await cleanup.execute(
                    delete(RequestBatch).where(RequestBatch.id == batch_id)
                )
            if employee_id is not None:
                await cleanup.execute(
                    delete(Employee).where(Employee.id == employee_id)
                )
            await cleanup.commit()
