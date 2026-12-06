"""Служебные цифры «Обзора»: счётчики бесед и заявок плюс сумма выкупа за сегодня.

Эксперимент, не основной продукт: файл удаляется вместе с остальными
``tests/test_miniapp_*.py`` (реестр — ``docs/MINIAPP_EXPERIMENT.md``).
"""

from __future__ import annotations

# Imported pytest fixtures are intentionally reused as test parameter names.
# ruff: noqa: F811
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientGroup, Deal, DealOutcome, RequestStatus
from app.services import purchase_report_service
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    login,
    make_request,
    miniapp_client,  # noqa: F401
    money_keys,
    spy_through,
)

TODAY = datetime.now(UTC)


async def _deal(
    session: AsyncSession,
    *,
    employee_id: int,
    closed_at: datetime,
    outcome: DealOutcome = DealOutcome.won,
    final_price: Decimal = Decimal("1000.00"),
    qty: int = 2,
    status: RequestStatus = RequestStatus.closed,
) -> Deal:
    request = await make_request(session, employee_id=employee_id, status=status)
    deal = Deal(
        request_id=request.id,
        final_price=final_price,
        purchased_qty=qty,
        client_unit_price=Decimal("1500.00"),
        outcome=outcome,
        closed_at=closed_at,
    )
    session.add(deal)
    await session.flush()
    return deal


async def _group(session: AsyncSession, chat_id: int, *, active: bool) -> ClientGroup:
    group = ClientGroup(chat_id=chat_id, title="Клиент", active=active)
    session.add(group)
    await session.flush()
    return group


async def test_stats_counts_open_chats_and_requests(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
    seed_employee,  # noqa: PT001
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    # Seed-фикстуры уже создают заявки; сравниваем прирост, а не абсолютные числа.
    base = (await miniapp_client.get("/miniapp/stats")).json()

    await _group(db_session, -1001, active=True)
    await _group(db_session, -1002, active=True)
    await _group(db_session, -1003, active=False)
    employee_id = int(seed_employee.id)
    for status in (RequestStatus.open, RequestStatus.priced):
        await make_request(db_session, employee_id=employee_id, status=status)
    await make_request(db_session, employee_id=employee_id, status=RequestStatus.closed)
    await make_request(
        db_session, employee_id=employee_id, status=RequestStatus.cancelled
    )
    for closed_at, outcome in (
        (TODAY, DealOutcome.won),
        (TODAY - timedelta(days=2), DealOutcome.won),
        (TODAY, DealOutcome.lost),
    ):
        await _deal(
            db_session, employee_id=employee_id, closed_at=closed_at, outcome=outcome
        )

    body = (await miniapp_client.get("/miniapp/stats")).json()

    # Каждая сделка несёт свою закрытую заявку, поэтому «завершено» прибавляется на 5.
    # Выключенная владельцем группа тоже считается открытой беседой: плитку задаёт
    # closed_at, а не active, иначе она расходится с лентой «Активные».
    assert body["chats_open"] - base["chats_open"] == 3, body
    assert body["requests_active"] - base["requests_active"] == 2, body
    assert body["requests_closed"] - base["requests_closed"] == 5, body
    assert body["deals_today"] - base["deals_today"] == 1, body
    assert body["purchase_amount"] == "2000.00", body


async def test_stats_money_leaves_as_string(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
    seed_employee,  # noqa: PT001
) -> None:
    await _deal(db_session, employee_id=int(seed_employee.id), closed_at=TODAY)
    await login(miniapp_client, OWNER_TG_ID)

    response = await miniapp_client.get("/miniapp/stats")
    payload = response.json()

    assert response.status_code == 200, payload
    assert money_keys(payload) == [], payload


async def test_stats_is_owner_only(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner,  # noqa: PT001
    seed_employee,  # noqa: PT001
) -> None:
    await login(miniapp_client, EMPLOYEE_TG_ID)
    assert (await miniapp_client.get("/miniapp/stats")).status_code == 403


async def test_stats_reuses_purchase_report_helper(
    miniapp_client: AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    seed_owner,  # noqa: PT001
) -> None:
    """Сумма берётся из того же кода, что печатает отчёт бота, а не из нового SQL."""
    spy = spy_through(monkeypatch, purchase_report_service, "purchase_totals_for_day")
    await login(miniapp_client, OWNER_TG_ID)

    assert (await miniapp_client.get("/miniapp/stats")).status_code == 200
    assert len(spy.calls) == 1, spy.calls
