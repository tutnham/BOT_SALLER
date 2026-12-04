"""Кнопки навигации: ответ на callback, мастера, клавиатура, меню команд."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Request, RequestPriceSelection, RequestStatus
from app.handlers.employee_home import handle_employee_callback, handle_employee_home_text
from app.handlers.employee_inbox import handle_inbox_callback
from app.handlers.request_status_callbacks import handle_request_status_callback
from app.services import admin_service
from app.telegram.home_buttons import bot_commands, home_rows
from app.telegram.keyboards import CallbackData
from app.telegram.webhook_router import _route_callback
from tests.conftest import MockTelegramClient


def test_home_rows_follow_role_and_rfq() -> None:
    employee = home_rows("employee", rfq_enabled=False)
    assert employee == [
        ["Новый запрос", "Мои заявки"],
        ["Собранные цены", "Помощь"],
    ]
    assert ["Неразобранные ответы"] in home_rows("employee", rfq_enabled=True)
    assert home_rows("owner", rfq_enabled=False)[0] == ["Меню", "Заявки"]
    assert {item["command"] for item in bot_commands("employee")} == {
        "menu",
        "help",
        "status",
        "cancel",
    }
    assert {item["command"] for item in bot_commands("owner")} == {"menu", "report", "help"}


async def _request(session: AsyncSession, employee_id: int) -> Request:
    request = Request(
        group_chat_id=-1001,
        employee_id=employee_id,
        source_text="iPhone 17 Air 256GB Black",
        status=RequestStatus.awaiting_answers,
        requested_qty=1,
    )
    session.add(request)
    await session.flush()
    return request


def _query(action: str, request_id: int, telegram_id: int, *, message_id: int = 77, chat_id: int | None = None) -> dict:
    data = CallbackData(namespace="reqstatus", action=action, arg=request_id).encode()
    return {
        "id": f"cb-{action}",
        "from": {"id": telegram_id},
        "data": data,
        "message": {
            "message_id": message_id,
            "chat": {"id": chat_id if chat_id is not None else telegram_id, "type": "private"},
        },
    }


@pytest.mark.asyncio
async def test_refresh_edits_private_card(db_session: AsyncSession, seed_employee) -> None:
    request = await _request(db_session, seed_employee.id)
    telegram = MockTelegramClient()
    result = await handle_request_status_callback(
        db_session,
        _query("refresh", request.id, seed_employee.telegram_id),
        telegram=telegram,
    )
    assert result == "ok"
    assert telegram.edited[0][1] == 77
    assert telegram.sent == []
    assert len(telegram.answer_callbacks) == 1


@pytest.mark.asyncio
async def test_refresh_sends_when_edit_fails(db_session: AsyncSession, seed_employee) -> None:
    request = await _request(db_session, seed_employee.id)
    telegram = MockTelegramClient()
    telegram.fail_edit = True
    await handle_request_status_callback(
        db_session,
        _query("refresh", request.id, seed_employee.telegram_id),
        telegram=telegram,
    )
    assert telegram.edited == []
    assert telegram.sent


@pytest.mark.asyncio
async def test_bargain_and_recheck_rfq_off_do_not_ask_for_a_command(
    db_session: AsyncSession, seed_employee, rfq_off: None
) -> None:
    request = await _request(db_session, seed_employee.id)
    for action in ("bargain", "recheck"):
        telegram = MockTelegramClient()
        await handle_request_status_callback(
            db_session,
            _query(action, request.id, seed_employee.telegram_id),
            telegram=telegram,
        )
        assert telegram.answer_callbacks[0][1]
        assert "команд" not in (telegram.answer_callbacks[0][1] or "")
        assert "Рассылка" in (telegram.sent[0][1])


@pytest.mark.asyncio
async def test_bargain_rfq_on_opens_price_dialog(db_session: AsyncSession, seed_employee) -> None:
    request = await _request(db_session, seed_employee.id)
    telegram = MockTelegramClient()
    await handle_request_status_callback(
        db_session,
        _query("bargain", request.id, seed_employee.telegram_id),
        telegram=telegram,
    )
    dialog = await admin_service.get_dialog(db_session, seed_employee.telegram_id)
    assert dialog is not None
    assert dialog.state == "emp_await_price"
    assert "Отмена" in str(telegram.sent[-1][2])


@pytest.mark.asyncio
async def test_recheck_rfq_on_schedules(db_session: AsyncSession, seed_employee) -> None:
    request = await _request(db_session, seed_employee.id)
    telegram = MockTelegramClient()
    await handle_request_status_callback(
        db_session,
        _query("recheck", request.id, seed_employee.telegram_id),
        telegram=telegram,
    )
    assert "повторная проверка" in telegram.sent[-1][1]


@pytest.mark.asyncio
async def test_bad_price_keeps_dialog(db_session: AsyncSession, seed_employee) -> None:
    request = await _request(db_session, seed_employee.id)
    await admin_service.set_dialog(
        db_session,
        telegram_id=seed_employee.telegram_id,
        state="emp_await_price",
        payload={"request_id": request.id, "kind": "req_deal", "employee_id": seed_employee.id},
    )
    telegram = MockTelegramClient()
    consumed = await handle_employee_home_text(
        db_session,
        {"text": "не цена"},
        chat_id=seed_employee.telegram_id,
        employee_id=seed_employee.id,
        telegram_id=seed_employee.telegram_id,
        is_private_chat=True,
        telegram=telegram,
    )
    assert consumed is True
    dialog = await admin_service.get_dialog(db_session, seed_employee.telegram_id)
    assert dialog is not None
    assert dialog.state == "emp_await_price"


@pytest.mark.asyncio
async def test_pending_replies_hidden_when_rfq_off(
    db_session: AsyncSession, seed_employee, rfq_off: None
) -> None:
    telegram = MockTelegramClient()
    consumed = await handle_employee_home_text(
        db_session,
        {"text": "Неразобранные ответы"},
        chat_id=seed_employee.telegram_id,
        employee_id=seed_employee.id,
        telegram_id=seed_employee.telegram_id,
        is_private_chat=True,
        telegram=telegram,
    )
    assert consumed is True
    assert "Рассылка" in telegram.sent[0][1]


@pytest.mark.asyncio
async def test_inbox_callback_is_answered(db_session: AsyncSession, seed_employee) -> None:
    telegram = MockTelegramClient()
    data = CallbackData(namespace="inbox", action="ignore", arg=999999).encode()
    await handle_inbox_callback(
        db_session,
        {
            "id": "inbox-1",
            "from": {"id": seed_employee.telegram_id},
            "data": data,
            "message": {"chat": {"id": seed_employee.telegram_id}},
        },
        telegram=telegram,
    )
    assert len(telegram.answer_callbacks) == 1


@pytest.mark.asyncio
async def test_cancel_asks_before_changing_status(db_session: AsyncSession, seed_employee) -> None:
    request = await _request(db_session, seed_employee.id)
    telegram = MockTelegramClient()
    data = CallbackData(namespace="emp", action="req_cancel", arg=request.id).encode()
    await handle_employee_callback(
        db_session,
        {
            "id": "cancel-1",
            "from": {"id": seed_employee.telegram_id},
            "data": data,
            "message": {
                "message_id": 5,
                "chat": {"id": seed_employee.telegram_id, "type": "private"},
            },
        },
        telegram=telegram,
    )
    await db_session.refresh(request)
    assert request.status == RequestStatus.awaiting_answers
    assert "Отменить заявку" in telegram.edited[0][2]


@pytest.mark.asyncio
async def test_deal_button_shows_published_price(db_session: AsyncSession, seed_employee, rfq_off: None) -> None:
    request = await _request(db_session, seed_employee.id)
    db_session.add(
        RequestPriceSelection(
            request_id=request.id,
            status="published",
            purchase_unit_price=Decimal("85000.00"),
            selection_version=1,
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    data = CallbackData(namespace="emp", action="req_deal", arg=request.id).encode()
    await handle_employee_callback(
        db_session,
        {
            "id": "deal-1",
            "from": {"id": seed_employee.telegram_id},
            "data": data,
            "message": {
                "message_id": 6,
                "chat": {"id": seed_employee.telegram_id, "type": "private"},
            },
        },
        telegram=telegram,
    )
    body = telegram.edited[0][2]
    markup = str(telegram.edited[0][3])
    assert "85000" in body
    assert "Зафиксировать по" in markup
    assert "deal_ok" in markup


@pytest.mark.asyncio
async def test_request_list_paginates_and_goes_back(db_session: AsyncSession, seed_employee) -> None:
    for index in range(9):
        db_session.add(
            Request(
                group_chat_id=-1001,
                employee_id=seed_employee.id,
                source_text=f"item {index}",
                status=RequestStatus.awaiting_answers,
                requested_qty=1,
            )
        )
    await db_session.flush()
    telegram = MockTelegramClient()
    data = CallbackData(namespace="emp", action="menu_requests", page=1).encode()
    await handle_employee_callback(
        db_session,
        {
            "id": "list-1",
            "from": {"id": seed_employee.telegram_id},
            "data": data,
            "message": {
                "message_id": 8,
                "chat": {"id": seed_employee.telegram_id, "type": "private"},
            },
        },
        telegram=telegram,
    )
    markup = str(telegram.edited[0][3])
    assert "menu_requests" in markup
    assert "◀ Назад" in markup


@pytest.mark.asyncio
async def test_stale_and_sup_callbacks_are_answered(
    db_session: AsyncSession, seed_employee, mock_telegram: MockTelegramClient, webhook_client, rfq_off: None
) -> None:
    await _route_callback(
        db_session,
        {
            "id": "stale-1",
            "from": {"id": seed_employee.telegram_id},
            "data": "not-a-callback",
            "message": {"chat": {"id": 1}},
        },
    )
    assert mock_telegram.answer_callbacks[-1][1] == "Кнопка устарела, откройте меню."
    mock_telegram.answer_callbacks.clear()
    await _route_callback(
        db_session,
        {
            "id": "sup-1",
            "from": {"id": seed_employee.telegram_id},
            "data": CallbackData(namespace="sup", action="bind_other", arg=1).encode(),
            "message": {"chat": {"id": 1, "type": "private"}},
        },
    )
    assert len(mock_telegram.answer_callbacks) == 1
    assert "Рассылка" in (mock_telegram.answer_callbacks[0][1] or "")


@pytest.mark.asyncio
async def test_each_namespace_answers_once(
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    mock_telegram: MockTelegramClient,
    webhook_client,
) -> None:
    cases = [
        ("emp", "menu_requests", seed_employee.telegram_id),
        ("admin", "main_menu", seed_owner.telegram_id),
        ("inbox", "ignore", seed_employee.telegram_id),
        ("batch", "preview", seed_employee.telegram_id),
        ("price", "nope", seed_employee.telegram_id),
        ("sup", "bind_other", seed_employee.telegram_id),
        ("reprice", "nope", seed_employee.telegram_id),
        ("chanprice", "nope", seed_employee.telegram_id),
        ("reqstatus", "prices", seed_employee.telegram_id),
    ]
    for namespace, action, telegram_id in cases:
        mock_telegram.answer_callbacks.clear()
        await _route_callback(
            db_session,
            {
                "id": f"{namespace}-once",
                "from": {"id": telegram_id},
                "data": CallbackData(namespace=namespace, action=action, arg=999999).encode(),
                "message": {
                    "message_id": 3,
                    "chat": {"id": telegram_id, "type": "private"},
                },
            },
        )
        assert len(mock_telegram.answer_callbacks) == 1, namespace
