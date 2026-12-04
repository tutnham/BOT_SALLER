from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.db.models import Employee, RequestPriceState, RequestStatus, TelegramOutbox
from app.db.unit_of_work import caller_owns_transaction
from app.services import first_price_publication_service as publication
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    login,
    make_request,
    miniapp_client,  # noqa: F401
)


@pytest.mark.parametrize("actor", [EMPLOYEE_TG_ID, OWNER_TG_ID])
async def test_parser_uses_shared_service_and_keeps_cheaper_notice_private(
    miniapp_client, db_session, seed_employee, seed_owner, monkeypatch, mock_telegram, actor  # noqa: F811
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    calls = []

    async def publish(session, row):
        assert caller_owns_transaction.get()
        calls.append(row.id)
        if row.price_state == RequestPriceState.published:
            return "already", ""
        session.add(TelegramOutbox(
            dedupe_key=f"request:{row.id}:price-list", request_id=row.id,
            chat_id=row.group_chat_id, kind="client_price", text="Цена: 90000 ₽", status="pending",
        ))
        row.price_state = RequestPriceState.published
        await session.flush()
        return "sent", "Более дешёвый закуп: 85000 ₽ — Поставщик"

    monkeypatch.setattr(publication, "publish_parser_price_safe", publish)
    await login(miniapp_client, actor)
    detail = (await miniapp_client.get(f"/miniapp/requests/{request.id}")).json()
    assert "parser" in {action["key"] for action in detail["actions"]}
    path = f"/miniapp/requests/{request.id}/parser"
    first = await miniapp_client.post(path)
    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "sent"
    assert "в очередь" in first.json()["bot_text"]
    assert "85000" in first.json()["bot_text"]
    second = await miniapp_client.post(path)
    assert second.status_code == 200 and second.json()["outcome"] == "already"
    rows = list(await db_session.scalars(select(TelegramOutbox)))
    assert len(rows) == 2
    client_row = next(row for row in rows if row.kind == "client_price")
    staff_row = next(row for row in rows if row.kind == "staff_notice")
    assert client_row.chat_id == request.group_chat_id
    assert "85000" not in client_row.text
    assert staff_row.chat_id == actor and "85000" in staff_row.text
    assert calls == [request.id, request.id]
    assert not caller_owns_transaction.get()
    assert mock_telegram.sent == []


async def test_parser_cannot_touch_foreign_or_closed_request(
    miniapp_client, db_session, seed_employee, monkeypatch  # noqa: F811
):
    other = Employee(telegram_id=100001999, name="Другой", active=True)
    db_session.add(other)
    await db_session.flush()
    foreign = await make_request(db_session, employee_id=other.id)
    closed = await make_request(db_session, employee_id=seed_employee.id, status=RequestStatus.closed)
    foreign_id, closed_id = foreign.id, closed.id
    await db_session.commit()

    async def forbidden(*args, **kwargs):
        raise AssertionError("No publication for forbidden requests")

    monkeypatch.setattr(publication, "publish_parser_price_safe", forbidden)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    assert (await miniapp_client.post(f"/miniapp/requests/{foreign_id}/parser")).status_code == 404
    assert (await miniapp_client.post(f"/miniapp/requests/{closed_id}/parser")).status_code == 409
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0


async def test_parser_failure_rolls_back_price_and_outbox(
    miniapp_client, db_session, seed_employee, monkeypatch  # noqa: F811
):
    request = await make_request(db_session, employee_id=seed_employee.id)
    request_id = request.id
    await db_session.commit()

    async def fail(session, row):
        row.price_state = RequestPriceState.published
        session.add(TelegramOutbox(
            dedupe_key="failed-parser", request_id=row.id, chat_id=row.group_chat_id,
            kind="client_price", text=str(Decimal("90000")), status="pending",
        ))
        await session.flush()
        raise RuntimeError("parser route rollback")

    monkeypatch.setattr(publication, "publish_parser_price_safe", fail)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    with pytest.raises(RuntimeError, match="parser route rollback"):
        await miniapp_client.post(f"/miniapp/requests/{request_id}/parser")
    await db_session.refresh(request)
    assert request.price_state != RequestPriceState.published
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
    assert not caller_owns_transaction.get()
