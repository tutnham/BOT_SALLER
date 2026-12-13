"""Tests for owner admin menu via inline callbacks."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdminDialog,
    Employee,
    Owner,
    ProductCategory,
    Request,
    RequestStatus,
    Supplier,
    SupplierCategory,
    SupplierChat,
    SupplierChatType,
)
from app.services import parser_client
from app.telegram.keyboards import CallbackData
from app.utils.whitelist import is_employee
from tests.conftest import next_tg_update_id

OWNER_TG_ID = 300300300


def _callback_payload(
    owner_id: int,
    callback_id: str,
    data: CallbackData,
    *,
    chat_id: int = OWNER_TG_ID,
    message_id: int = 1,
) -> dict:
    return {
        "update_id": next_tg_update_id(),
        "callback_query": {
            "id": callback_id,
            "from": {"id": owner_id},
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id, "type": "private"},
            },
            "data": data.encode(),
        },
    }


def _menu_command_payload(owner_id: int, text: str = "/menu") -> dict:
    return {
        "update_id": 100,
        "message": {
            "message_id": 1,
            "from": {"id": owner_id},
            "chat": {"id": owner_id, "type": "private"},
            "text": text,
        },
    }


def _owner_text_payload(
    owner_id: int,
    *,
    update_id: int,
    text: str = "",
    forward_from: dict | None = None,
    forward_origin: dict | None = None,
) -> dict:
    message: dict = {
        "message_id": update_id * 10,
        "from": {"id": owner_id},
        "chat": {"id": owner_id, "type": "private"},
        "text": text,
    }
    if forward_from is not None:
        message["forward_from"] = forward_from
    if forward_origin is not None:
        message["forward_origin"] = forward_origin
    return {"update_id": update_id, "message": message}


def _callback_data_from_markup(markup: dict | None) -> list[str]:
    if markup is None:
        return []
    rows = markup.get("inline_keyboard") or []
    result: list[str] = []
    for row in rows:
        for btn in row:
            data = btn.get("callback_data")
            if data:
                result.append(data)
    return result


@pytest.mark.asyncio
async def test_main_menu_has_employees_button(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
) -> None:
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_menu_command_payload(OWNER_TG_ID),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    callbacks = _callback_data_from_markup(_last_markup(mock_telegram))
    assert any(data.startswith("admin:requests:") for data in callbacks)
    assert any(data.startswith("admin:people_hub:") for data in callbacks)
    assert any(data.startswith("admin:settings_hub:") for data in callbacks)
    assert not any("employees" in data for data in callbacks)
    assert not any("business_status" in data for data in callbacks)

    mock_telegram.sent.clear()
    mock_telegram.edited.clear()
    resp_people = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_people_hub",
            CallbackData(namespace="admin", action="people_hub"),
        ),
        headers=webhook_headers,
    )
    assert resp_people.json()["status"] == "ok"
    people_callbacks = _callback_data_from_markup(_last_markup(mock_telegram))
    assert any(data.startswith("admin:employees:") for data in people_callbacks)
    assert any("client_groups" in data for data in people_callbacks)
    assert any(data.startswith("admin:suppliers:") for data in people_callbacks)

    mock_telegram.sent.clear()
    mock_telegram.edited.clear()
    resp_settings = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_settings_hub",
            CallbackData(namespace="admin", action="settings_hub"),
        ),
        headers=webhook_headers,
    )
    assert resp_settings.json()["status"] == "ok"
    settings_callbacks = _callback_data_from_markup(_last_markup(mock_telegram))
    assert any("markup_list" in data for data in settings_callbacks)
    assert any(data.startswith("admin:dlq:") for data in settings_callbacks)
    assert any("business_status" in data for data in settings_callbacks)


@pytest.mark.asyncio
async def test_add_employee_dialog(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_add",
            CallbackData(namespace="admin", action="employee_add_start"),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is not None
    assert dialog.state == "await_employee_name"

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=101, text="Менеджер А"),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is not None
    assert dialog.state == "await_employee_telegram_id"
    assert dialog.payload == {"name": "Менеджер А"}

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=102, text="777888999"),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    employee = (
        await db_session.execute(
            select(Employee).where(Employee.telegram_id == 777888999)
        )
    ).scalar_one_or_none()
    assert employee is not None
    assert employee.name == "Менеджер А"
    assert employee.active is True

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is None


@pytest.mark.asyncio
async def test_add_employee_via_forward_from(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_add2",
            CallbackData(namespace="admin", action="employee_add_start"),
        ),
        headers=webhook_headers,
    )
    await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=201, text="Менеджер B"),
        headers=webhook_headers,
    )
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(
            OWNER_TG_ID,
            update_id=202,
            forward_from={"id": 888777666, "is_bot": False},
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    employee = (
        await db_session.execute(
            select(Employee).where(Employee.telegram_id == 888777666)
        )
    ).scalar_one_or_none()
    assert employee is not None
    assert employee.name == "Менеджер B"


@pytest.mark.asyncio
async def test_add_employee_via_forward_origin(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_add3",
            CallbackData(namespace="admin", action="employee_add_start"),
        ),
        headers=webhook_headers,
    )
    await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=301, text="Менеджер C"),
        headers=webhook_headers,
    )
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(
            OWNER_TG_ID,
            update_id=302,
            forward_origin={
                "type": "user",
                "sender_user": {"id": 666555444, "is_bot": False},
            },
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    employee = (
        await db_session.execute(
            select(Employee).where(Employee.telegram_id == 666555444)
        )
    ).scalar_one_or_none()
    assert employee is not None


@pytest.mark.asyncio
async def test_add_employee_invalid_telegram_id_keeps_dialog(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_add4",
            CallbackData(namespace="admin", action="employee_add_start"),
        ),
        headers=webhook_headers,
    )
    await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=401, text="Менеджер D"),
        headers=webhook_headers,
    )
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=402, text="not-a-number"),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    count = (
        await db_session.execute(select(Employee).where(Employee.name == "Менеджер D"))
    ).scalars().all()
    assert count == []

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is not None
    assert dialog.state == "await_employee_telegram_id"


@pytest.mark.asyncio
async def test_add_employee_duplicate_inactive_rejected(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    db_session.add(
        Employee(telegram_id=555444333, name="Old Manager", active=False)
    )
    await db_session.flush()

    await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_add5",
            CallbackData(namespace="admin", action="employee_add_start"),
        ),
        headers=webhook_headers,
    )
    await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=501, text="New Manager"),
        headers=webhook_headers,
    )
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=502, text="555444333"),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    employees = (
        await db_session.execute(
            select(Employee).where(Employee.telegram_id == 555444333)
        )
    ).scalars().all()
    assert len(employees) == 1
    assert employees[0].active is False
    assert employees[0].name == "Old Manager"

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is not None
    assert dialog.state == "await_employee_telegram_id"


@pytest.mark.asyncio
async def test_toggle_employee_active(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    employee = Employee(telegram_id=111222333, name="Toggle Me", active=True)
    db_session.add(employee)
    await db_session.flush()

    payload = _callback_payload(
        OWNER_TG_ID,
        "cb_emp_toggle",
        CallbackData(namespace="admin", action="employee_toggle_active", arg=employee.id),
    )
    resp = await webhook_client.post(
        "/telegram/webhook", json=payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ok"

    await db_session.refresh(employee)
    assert employee.active is False
    assert await is_employee(db_session, employee.telegram_id) is False
    assert (
        await is_employee(db_session, employee.telegram_id, require_active=False) is True
    )


@pytest.mark.asyncio
async def test_deactivated_employee_ask_ignored(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_group_chat_id: int,
    seed_supplier_count: int,
) -> None:
    employee = Employee(telegram_id=444333222, name="Inactive Ask", active=False)
    db_session.add(employee)
    await db_session.flush()

    payload = {
        "update_id": 60001,
        "message": {
            "message_id": 600010,
            "from": {"id": employee.telegram_id, "first_name": "Inactive"},
            "chat": {"id": seed_group_chat_id, "type": "supergroup"},
            "text": "/ask iPhone 17 256GB",
        },
    }
    resp = await webhook_client.post(
        "/telegram/webhook", json=payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ignored"


@pytest.mark.asyncio
async def test_menu_callback_requires_owner(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
) -> None:
    payload = _callback_payload(999, "cb1", CallbackData(namespace="admin", action="main_menu"))
    resp = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    assert resp.json()["status"] == "ignored"


@pytest.mark.asyncio
async def test_add_supplier_dialog(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    # Open menu
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_menu_command_payload(OWNER_TG_ID),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    # Click add supplier
    payload = _callback_payload(
        OWNER_TG_ID,
        "cb2",
        CallbackData(namespace="admin", action="supplier_add_start"),
    )
    resp = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    assert resp.json()["status"] == "ok"

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is not None
    assert dialog.state == "await_supplier_name"

    # Send name
    text_payload = {
        "update_id": 101,
        "message": {
            "message_id": 2,
            "from": {"id": OWNER_TG_ID},
            "chat": {"id": OWNER_TG_ID, "type": "private"},
            "text": "New Supplier",
        },
    }
    resp = await webhook_client.post(
        "/telegram/webhook", json=text_payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ok"

    supplier = (
        await db_session.execute(
            select(Supplier).where(Supplier.name == "New Supplier")
        )
    ).scalar_one_or_none()
    assert supplier is not None
    assert supplier.active is True

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is not None
    assert dialog.state == "await_supplier_bind"
    assert dialog.payload["supplier_id"] == supplier.id


@pytest.mark.asyncio
async def test_toggle_supplier_rfq(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
) -> None:
    supplier = seed_suppliers[0]
    payload = _callback_payload(
        OWNER_TG_ID,
        "cb",
        CallbackData(namespace="admin", action="supplier_toggle_rfq", arg=supplier.id),
    )
    resp = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    assert resp.json()["status"] == "ok"

    await db_session.refresh(supplier)
    assert supplier.rfq_enabled is False


@pytest.mark.asyncio
async def test_supplier_category_toggle_from_menu(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
) -> None:
    supplier = seed_suppliers[0]
    open_payload = _callback_payload(
        OWNER_TG_ID,
        "cb_cats",
        CallbackData(namespace="admin", action="sup_cat", arg=supplier.id),
    )
    resp = await webhook_client.post(
        "/telegram/webhook", json=open_payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ok"

    toggle_payload = _callback_payload(
        OWNER_TG_ID,
        "cb_cat_tog",
        CallbackData(
            namespace="admin",
            action="sup_cat_tog",
            arg=supplier.id,
            page=1,
        ),
    )
    resp = await webhook_client.post(
        "/telegram/webhook", json=toggle_payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ok"

    rows = (
        await db_session.execute(
            select(SupplierCategory.category).where(
                SupplierCategory.supplier_id == supplier.id
            )
        )
    ).scalars().all()
    assert ProductCategory.samsung.value not in set(rows)
    assert ProductCategory.apple.value in set(rows)


@pytest.mark.asyncio
async def test_set_default_chat(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
) -> None:
    supplier = seed_suppliers[0]
    chat = SupplierChat(
        supplier_id=supplier.id,
        chat_id=-100500,
        chat_type=SupplierChatType.supergroup,
        active=True,
    )
    db_session.add(chat)
    await db_session.flush()

    payload = _callback_payload(
        OWNER_TG_ID,
        "cb",
        CallbackData(
            namespace="admin",
            action="supplier_set_default",
            arg=supplier.id,
            page=chat.chat_id,
        ),
    )
    resp = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    assert resp.json()["status"] == "ok"

    await db_session.refresh(chat)
    assert chat.is_default is True


@pytest.mark.asyncio
async def test_idempotent_callback(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    payload = _callback_payload(
        OWNER_TG_ID,
        "cb",
        CallbackData(namespace="admin", action="main_menu"),
    )
    resp1 = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    resp2 = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    assert resp1.json()["status"] == "ok"
    assert resp2.json()["status"] == "duplicate"


class _FakeParserChannel:
    def __init__(
        self,
        id: int,
        channel_id: int | None,
        username: str | None,
        title: str | None,
        is_active: bool,
        *,
        purpose: str = "supplier_price_source",
        status: str | None = None,
    ):
        self.id = id
        self.channel_id = channel_id
        self.username = username
        self.title = title
        self.is_active = is_active
        self.purpose = purpose
        self.status = status or ("active" if is_active else "pending")
        self.error_text = None


def _button_labels(markup: dict | None) -> list[str]:
    if markup is None:
        return []
    return [
        btn.get("text", "")
        for row in markup.get("inline_keyboard") or []
        for btn in row
    ]


@pytest.mark.asyncio
async def test_price_channel_delete_callback(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted_ids: list[int] = []
    listed: list[int] = []

    async def _delete(channel_id: int) -> None:
        deleted_ids.append(channel_id)

    async def _list() -> list[_FakeParserChannel]:
        listed.append(1)
        return [_FakeParserChannel(7, -100500, "@prices", "Prices", True)]

    monkeypatch.setattr(parser_client, "delete_channel", _delete)
    monkeypatch.setattr(parser_client, "list_channels", _list)

    payload = _callback_payload(
        OWNER_TG_ID,
        "cb_del",
        CallbackData(namespace="admin", action="price_channel_delete", arg=7),
    )
    resp = await webhook_client.post("/telegram/webhook", json=payload, headers=webhook_headers)
    assert resp.json()["status"] == "ok"
    assert deleted_ids == [7]
    assert listed 


@pytest.mark.asyncio
async def test_price_channels_list_shows_real_statuses(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(1, -100111, "@active_ch", "Active", True, status="active"),
            _FakeParserChannel(2, None, "@pending_ch", "Pending", True, status="pending"),
            _FakeParserChannel(3, None, "@failed_ch", "Failed", True, status="failed"),
            _FakeParserChannel(4, -100444, "@deleted_ch", "Deleted", False, status="failed"),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_list",
            CallbackData(namespace="admin", action="price_channels"),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    markup = mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]
    labels = _button_labels(markup)
    assert any(label.startswith("✅") and "Active" in label for label in labels)
    assert any(label.startswith("⏳") and "Pending" in label for label in labels)
    assert any(label.startswith("❌") and "Failed" in label for label in labels)
    assert not any("Deleted" in label or "удалён" in label for label in labels)
    assert labels.count("Удалить") == 3
    assert "Восстановить" not in labels
    list_text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    assert "Active" in list_text
    assert "Pending" in list_text
    assert "Failed" in list_text
    assert "Deleted" not in list_text
    assert "(удалён)" not in list_text


@pytest.mark.asyncio
async def test_price_channels_list_marks_unbound_channel(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Непривязанный канал выглядит добавленным, но в прайс не попадает (A4)."""

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(1, -100111, "@bound", "Bound", True, status="active"),
            _FakeParserChannel(2, -100222, "@loose", "Loose", True, status="active"),
            _FakeParserChannel(3, None, "@warming", "Warming", True, status="pending"),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)
    seed_suppliers[0].price_channel_id = -100111
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID, "cb_unbound", CallbackData(namespace="admin", action="price_channels")
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    markup = mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]
    labels = _button_labels(markup)
    text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]

    assert any("Bound" in label and "не привязан" not in label for label in labels)
    assert any("Loose" in label and "⚠️ не привязан" in label for label in labels)
    assert labels.count("Привязать") == 1
    # Готовность ещё не привязка: канал без Telegram id остаётся без кнопки.
    assert not any("Warming" in label and "⚠️" in label for label in labels)
    assert "Непривязанных каналов: 1" in text


@pytest.mark.asyncio
async def test_price_channel_bind_from_channels_screen(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return [_FakeParserChannel(9, -100999, "@loose", "Loose", True, status="active")]

    monkeypatch.setattr(parser_client, "list_channels", _list)
    target = seed_suppliers[1]
    target.price_channel_id = None

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bind_open",
            CallbackData(namespace="admin", action="price_channel_bind", arg=9),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    markup = mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]
    assert target.name in _button_labels(markup)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bind_pick",
            CallbackData(
                namespace="admin", action="price_channel_bind_pick", arg=9, page=int(target.id)
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(target)
    assert target.price_channel_id == -100999
    assert target.price_channel_username == "@loose"
    text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    assert "привязан к поставщику" in text


@pytest.mark.asyncio
async def test_price_channel_bind_rejects_unready_channel(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return [_FakeParserChannel(9, None, "@warming", "Warming", True, status="pending")]

    monkeypatch.setattr(parser_client, "list_channels", _list)
    target = seed_suppliers[1]
    target.price_channel_id = None

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bind_pending",
            CallbackData(
                namespace="admin", action="price_channel_bind_pick", arg=9, page=int(target.id)
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(target)
    assert target.price_channel_id is None
    text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    assert "ещё не готов" in text


@pytest.mark.asyncio
async def test_price_channel_restore_callback(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    added: list[tuple[str, str]] = []

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(
                4,
                -100444,
                "deleted_ch",
                "Deleted",
                False,
                purpose="monitoring",
                status="failed",
            )
        ]

    async def _add(handle: str, purpose: str = "supplier_price_source") -> object:
        added.append((handle, purpose))
        return _FakeParserChannel(4, -100444, "deleted_ch", "Deleted", True, status="pending")

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "add_channel", _add)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_restore",
            CallbackData(namespace="admin", action="price_channel_restore", arg=4),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    assert added == [("@deleted_ch", "monitoring")]
    last_text = (
        mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    )
    assert "восстанавливается" in last_text


@pytest.mark.asyncio
async def test_price_channel_restore_numeric_fallback(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    added: list[str] = []

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(5, -100555, None, "Numeric", False, status="failed")
        ]

    async def _add(handle: str, purpose: str = "supplier_price_source") -> object:
        added.append(handle)
        return _FakeParserChannel(5, -100555, None, "Numeric", True, status="pending")

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "add_channel", _add)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_restore_num",
            CallbackData(namespace="admin", action="price_channel_restore", arg=5),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    assert added == ["-100555"]


@pytest.mark.asyncio
async def test_price_channel_restore_error_shows_friendly_message(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(4, -100444, "deleted_ch", "Deleted", False, status="failed")
        ]

    async def _add(handle: str, purpose: str = "supplier_price_source") -> object:
        raise parser_client.ParserClientError("parser_transport_error:connection refused")

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "add_channel", _add)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_restore_err",
            CallbackData(namespace="admin", action="price_channel_restore", arg=4),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    last_text = (
        mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    )
    assert "Не удалось восстановить канал" in last_text
    assert "parser_transport_error" not in last_text


@pytest.mark.asyncio
async def test_supplier_channel_pick_excludes_deleted_channels(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(1, -100111, "active_ch", "Active", True, status="active"),
            _FakeParserChannel(4, -100444, "deleted_ch", "Deleted", False, status="failed"),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_sup_ch",
            CallbackData(namespace="admin", action="supplier_channel", arg=1),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    markup = mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]
    labels = _button_labels(markup)
    assert any("active_ch" in label for label in labels)
    assert not any("deleted_ch" in label for label in labels)


@pytest.mark.asyncio
async def test_price_channel_add_duplicate_shows_friendly_error(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return []

    async def _add(handle: str) -> object:
        raise parser_client.ParserClientError("parser_http_409")

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "add_channel", _add)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_add_dup",
            CallbackData(namespace="admin", action="price_channel_add_start"),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    text_payload = {
        "update_id": next_tg_update_id(),
        "message": {
            "message_id": 2,
            "from": {"id": OWNER_TG_ID},
            "chat": {"id": OWNER_TG_ID, "type": "private"},
            "text": "@duplicate_channel",
        },
    }
    resp = await webhook_client.post(
        "/telegram/webhook", json=text_payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ok"
    last_text = mock_telegram.sent[-1][1]
    assert "уже добавлен" in last_text
    assert "parser_http_409" not in last_text


@pytest.mark.asyncio
async def test_price_channel_delete_error_shows_friendly_message(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _delete(channel_id: int) -> None:
        raise parser_client.ParserClientError("parser_transport_error:connection refused")

    async def _list() -> list[_FakeParserChannel]:
        return [_FakeParserChannel(7, -100500, "@prices", "Prices", True)]

    monkeypatch.setattr(parser_client, "delete_channel", _delete)
    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_del_err",
            CallbackData(namespace="admin", action="price_channel_delete", arg=7),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    last_text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    assert "Не удалось удалить канал" in last_text
    assert "parser_transport_error" not in last_text


@pytest.mark.asyncio
async def test_price_channel_add_dialog(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    added: list[str] = []

    async def _list() -> list[_FakeParserChannel]:
        return []

    async def _add(handle: str) -> object:
        added.append(handle)
        return _FakeParserChannel(3, -100300, handle, "New", True)

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "add_channel", _add)

    # Start add dialog
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_add",
            CallbackData(namespace="admin", action="price_channel_add_start"),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    # Send channel handle
    text_payload = {
        "update_id": 101,
        "message": {
            "message_id": 2,
            "from": {"id": OWNER_TG_ID},
            "chat": {"id": OWNER_TG_ID, "type": "private"},
            "text": "@supplier_prices",
        },
    }
    resp = await webhook_client.post(
        "/telegram/webhook", json=text_payload, headers=webhook_headers
    )
    assert resp.json()["status"] == "ok"
    assert added == ["@supplier_prices"]
    sent_text = "\n".join(item[1] for item in mock_telegram.sent)
    assert "добавлен" in sent_text
    assert "Канал прайса" in sent_text
    list_text = mock_telegram.sent[-1][1]
    assert "New" in list_text
    assert "Список пуст." not in list_text


@pytest.mark.asyncio
async def test_bind_supplier_price_channel_stores_telegram_channel_id(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supplier = Supplier(name="Bind Test", active=True, rfq_enabled=True)
    db_session.add(supplier)
    await db_session.flush()

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(5, -1007777777777, "@ready_prices", "Ready", True),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bind",
            CallbackData(
                namespace="admin",
                action="supplier_bind_ch",
                arg=supplier.id,
                page=5,
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.price_channel_id == -1007777777777
    assert supplier.price_channel_username == "@ready_prices"


@pytest.mark.asyncio
async def test_bind_pending_channel_refused(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supplier = Supplier(name="Pending Test", active=True, rfq_enabled=True)
    db_session.add(supplier)
    await db_session.flush()

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(9, None, "@pending", "Pending", False),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_pending",
            CallbackData(
                namespace="admin",
                action="supplier_bind_ch",
                arg=supplier.id,
                page=9,
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.price_channel_id is None
    last_text = mock_telegram.edited[-1][2] if mock_telegram.edited else mock_telegram.sent[-1][1]
    assert "не готов" in last_text


@pytest.mark.asyncio
async def test_bind_channel_busy_refused(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taken = Supplier(
        name="Taken",
        active=True,
        price_channel_id=-1008888888888,
        price_channel_username="@busy",
    )
    target = Supplier(name="Target", active=True, rfq_enabled=True)
    db_session.add_all([taken, target])
    await db_session.flush()

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(11, -1008888888888, "@busy", "Busy", True),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_busy",
            CallbackData(
                namespace="admin",
                action="supplier_bind_ch",
                arg=target.id,
                page=11,
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(target)
    assert target.price_channel_id is None
    last_text = mock_telegram.edited[-1][2] if mock_telegram.edited else mock_telegram.sent[-1][1]
    assert "другому поставщику" in last_text


@pytest.mark.asyncio
async def test_unbind_supplier_price_channel(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
) -> None:
    supplier = Supplier(
        name="Unbind",
        active=True,
        price_channel_id=-100111,
        price_channel_username="@x",
    )
    db_session.add(supplier)
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_unbind",
            CallbackData(namespace="admin", action="supplier_unbind_ch", arg=supplier.id),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.price_channel_id is None
    assert supplier.price_channel_username is None


@pytest.mark.asyncio
async def test_bind_pending_channel_with_numeric_id_refused(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supplier = Supplier(name="Pending Numeric", active=True, rfq_enabled=True)
    db_session.add(supplier)
    await db_session.flush()

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(
                12,
                -1001234567890,
                None,
                "-1001234567890",
                True,
                status="pending",
            ),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_pending_id",
            CallbackData(
                namespace="admin",
                action="supplier_bind_ch",
                arg=supplier.id,
                page=12,
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.price_channel_id is None
    last_text = mock_telegram.edited[-1][2] if mock_telegram.edited else mock_telegram.sent[-1][1]
    assert "не готов" in last_text


@pytest.mark.asyncio
async def test_bind_resets_last_price_sync_at_when_channel_changes(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supplier = Supplier(
        name="Rebind",
        active=True,
        rfq_enabled=True,
        price_channel_id=-100111,
        price_channel_username="@old",
        last_price_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    db_session.add(supplier)
    await db_session.flush()

    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(15, -100222, "@new", "New", True, status="active"),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_rebind",
            CallbackData(
                namespace="admin",
                action="supplier_bind_ch",
                arg=supplier.id,
                page=15,
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.price_channel_id == -100222
    assert supplier.last_price_sync_at is None


@pytest.mark.asyncio
async def test_delete_price_channel_unbinds_supplier(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supplier = Supplier(
        name="Bound",
        active=True,
        price_channel_id=-100500,
        price_channel_username="@prices",
        last_price_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    db_session.add(supplier)
    await db_session.flush()

    async def _delete(channel_id: int) -> None:
        return None

    async def _list() -> list[_FakeParserChannel]:
        return [_FakeParserChannel(7, -100500, "@prices", "Prices", True, status="active")]

    monkeypatch.setattr(parser_client, "delete_channel", _delete)
    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_del_unbind",
            CallbackData(namespace="admin", action="price_channel_delete", arg=7),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.price_channel_id is None
    assert supplier.last_price_sync_at is None
    last_text = mock_telegram.edited[-1][2] if mock_telegram.edited else mock_telegram.sent[-1][1]
    assert "Снята привязка" in last_text


@pytest.mark.asyncio
async def test_price_channels_list_hides_non_price_purpose(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[_FakeParserChannel]:
        return [
            _FakeParserChannel(1, -100111, "@prices", "Prices", True, status="active"),
            _FakeParserChannel(
                2,
                -100222,
                "@news",
                "News",
                True,
                purpose="monitoring",
                status="active",
            ),
        ]

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_list_purpose",
            CallbackData(namespace="admin", action="price_channels"),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    list_text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    labels = _button_labels(
        mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]
    )
    assert "Prices" in list_text
    assert "News" in list_text
    assert any("News" in label for label in labels)


@pytest.mark.asyncio
async def test_set_supplier_telegram_id_and_start_dm_ok(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
) -> None:
    supplier = Supplier(name="TG Supplier", active=True, rfq_enabled=True)
    db_session.add(supplier)
    await db_session.flush()
    new_tgid = 400400400

    await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_tgid",
            CallbackData(namespace="admin", action="supplier_tgid_start", arg=supplier.id),
        ),
        headers=webhook_headers,
    )
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(
            OWNER_TG_ID,
            update_id=2001,
            text=str(new_tgid),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.telegram_id == new_tgid

    chat = await db_session.scalar(
        select(SupplierChat).where(
            SupplierChat.supplier_id == supplier.id,
            SupplierChat.chat_id == new_tgid,
        )
    )
    assert chat is not None
    assert chat.active is True

    start_resp = await webhook_client.post(
        "/telegram/webhook",
        json={
            "update_id": 2002,
            "message": {
                "message_id": 20,
                "from": {"id": new_tgid},
                "chat": {"id": new_tgid, "type": "private"},
                "text": "/start",
            },
        },
        headers=webhook_headers,
    )
    assert start_resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    assert supplier.dm_ok is True


@pytest.mark.asyncio
async def test_clear_supplier_telegram_id_deactivates_private_chat(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
) -> None:
    tgid = 400400401
    supplier = Supplier(
        name="Clear TG",
        active=True,
        telegram_id=tgid,
        dm_ok=True,
    )
    db_session.add(supplier)
    await db_session.flush()
    chat = SupplierChat(
        supplier_id=supplier.id,
        chat_id=tgid,
        chat_type=SupplierChatType.private,
        is_default=True,
        active=True,
    )
    db_session.add(chat)
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_clear",
            CallbackData(namespace="admin", action="supplier_tgid_clear", arg=supplier.id),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(supplier)
    await db_session.refresh(chat)
    assert supplier.telegram_id is None
    assert supplier.dm_ok is False
    assert chat.active is False
    assert chat.is_default is False


@pytest.mark.asyncio
async def test_request_menu_cancel_and_purge(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_employee: Employee,
    seed_group_chat_id: int,
    mock_telegram,
) -> None:
    request = Request(
        group_chat_id=seed_group_chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 17 Pro 256",
        status=RequestStatus.awaiting_answers,
    )
    db_session.add(request)
    await db_session.flush()
    request_id = request.id

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_req_list",
            CallbackData(namespace="admin", action="requests", arg=0, page=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    markup = mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]
    callbacks = _callback_data_from_markup(markup)
    assert any(f"req_detail:{request_id}:" in data for data in callbacks)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_req_cancel",
            CallbackData(
                namespace="admin", action="req_cancel", arg=request_id, page=0
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(request)
    assert request.status is RequestStatus.cancelled

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_req_purge",
            CallbackData(
                namespace="admin", action="req_purge", arg=request_id, page=0
            ),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    gone = await db_session.get(Request, request_id)
    assert gone is None


@pytest.mark.asyncio
async def test_bind_stop_cancels_open_request(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_employee: Employee,
    seed_suppliers: list[Supplier],
    seed_client_group,
    mock_telegram,
) -> None:
    from sqlalchemy import select

    from app.db.models import Quote
    from app.handlers.supplier_messages import handle_reply
    from app.services.request_service import create_request

    request, _ = await create_request(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 18 Pro Max 256GB",
        telegram=mock_telegram,
    )
    request_id = request.id
    supplier = seed_suppliers[0]
    assert supplier.telegram_id is not None

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bind_stop",
            CallbackData(namespace="admin", action="bind_stop", arg=request_id, page=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await db_session.refresh(request)
    assert request.status is RequestStatus.cancelled
    assert mock_telegram.edited
    assert "остановлена" in mock_telegram.edited[-1][2].lower()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bind_stop_again",
            CallbackData(namespace="admin", action="bind_stop", arg=request_id, page=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    mock_telegram.sent.clear()
    await handle_reply(
        db_session,
        {
            "message_id": 88001,
            "chat": {"id": supplier.telegram_id, "type": "private"},
            "from": {"id": supplier.telegram_id},
            "text": "127500",
        },
        telegram=mock_telegram,
    )
    quote = await db_session.scalar(
        select(Quote).where(
            Quote.request_id == request_id,
            Quote.supplier_id == supplier.id,
        )
    )
    assert quote is None


@pytest.mark.asyncio
async def test_delete_employee_without_requests(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
) -> None:
    extra = Employee(name="Временный", telegram_id=701701701, active=True)
    db_session.add(extra)
    await db_session.flush()
    extra_id = extra.id

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_del",
            CallbackData(namespace="admin", action="emp_del", arg=extra_id),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    assert await db_session.get(Employee, extra_id) is None


@pytest.mark.asyncio
async def test_delete_employee_blocked_when_has_requests(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_employee: Employee,
    seed_group_chat_id: int,
    mock_telegram,
) -> None:
    db_session.add(
        Request(
            group_chat_id=seed_group_chat_id,
            employee_id=seed_employee.id,
            source_text="MacBook",
            status=RequestStatus.open,
        )
    )
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_emp_blocked",
            CallbackData(namespace="admin", action="emp_del", arg=seed_employee.id),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    assert await db_session.get(Employee, seed_employee.id) is not None
    last_text = mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]
    assert "заявок" in last_text


@pytest.mark.asyncio
async def test_delete_supplier_from_menu(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_suppliers: list[Supplier],
) -> None:
    supplier = seed_suppliers[3]
    supplier_id = supplier.id

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_sup_del",
            CallbackData(namespace="admin", action="sup_del", arg=supplier_id),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    assert await db_session.get(Supplier, supplier_id) is None


def _last_text(mock_telegram) -> str:
    return mock_telegram.sent[-1][1] if mock_telegram.sent else mock_telegram.edited[-1][2]


async def _wait_manual_morning_price() -> None:
    from app.handlers.admin_menu import _manual_morning_price_tasks

    pending = list(_manual_morning_price_tasks)
    if pending:
        await asyncio.gather(*pending)


def _last_markup(mock_telegram):
    return mock_telegram.sent[-1][2] if mock_telegram.sent else mock_telegram.edited[-1][3]


@pytest.mark.asyncio
async def test_main_menu_has_parser_button(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
) -> None:
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_menu_command_payload(OWNER_TG_ID),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    callbacks = _callback_data_from_markup(_last_markup(mock_telegram))
    assert any(data.startswith("admin:price_hub:0:") for data in callbacks)

    mock_telegram.sent.clear()
    mock_telegram.edited.clear()
    resp_hub = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_price_hub",
            CallbackData(namespace="admin", action="price_hub", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp_hub.json()["status"] == "ok"

    hub_callbacks = _callback_data_from_markup(_last_markup(mock_telegram))
    assert any(data.startswith("admin:parser:0:") for data in hub_callbacks)
    assert any(data.startswith("admin:parser:2:") for data in hub_callbacks)
    labels = _button_labels(_last_markup(mock_telegram))
    assert "Боты поставщиков" in labels
    assert "Наценки" not in labels
    assert labels[0] == "▶ Запустить прайс"
    assert "Утвердить актуальный" not in labels


@pytest.mark.asyncio
async def test_parser_prices_tab_explains_empty_state(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
) -> None:
    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_prices",
            CallbackData(namespace="admin", action="parser", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    text = _last_text(mock_telegram)
    assert "Парсер — Цены" in text
    assert "Пусто." in text
    assert "Черновика прайса ещё не было." not in text
    assert "Почему прайс пуст" not in text
    labels = _button_labels(_last_markup(mock_telegram))
    assert "Каналы и статус" in labels
    assert "Боты-поставщик" in labels
    assert "▶ Запустить прайс" in labels
    assert "Назад" in labels


@pytest.mark.asyncio
async def test_parser_prices_tab_shows_collected_prices(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    seed_channel_supplier: Supplier,
    mock_telegram,
) -> None:
    from decimal import Decimal

    from app.db.models import ParsedItem, PriceListDraft, RawPrice

    raw = RawPrice(
        supplier_id=seed_channel_supplier.id,
        text="iPhone 16 256 80000",
        content_hash="parser-screen-iphone-16",
        source="channel_post",
        received_at=datetime.now(UTC),
    )
    db_session.add(raw)
    await db_session.flush()
    db_session.add_all(
        [
            ParsedItem(
                raw_price_id=raw.id,
                sku_key="iphone-16-256",
                model="iPhone 16",
                storage="256",
                price=Decimal("80000.00"),
                currency="RUB",
            ),
            PriceListDraft(items=[{"title": "iPhone 16 256", "our_price": "80800.00"}]),
        ]
    )
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_prices_data",
            CallbackData(namespace="admin", action="parser", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    text = _last_text(mock_telegram)
    assert "iPhone 16 256 — 80 000 ₽" in text
    assert "Черновик #" not in text
    assert "Почему прайс пуст" not in text


@pytest.mark.asyncio
async def test_parser_prices_tab_shows_regex_fallback_sanity(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    mock_telegram,
) -> None:
    from app.services.parser_diagnostics import (
        Reason,
        record_lookup_misses,
        record_price_sanity_counters,
    )
    from app.services.price_service import ParseStats

    from tests.conftest import MockTelegramClient

    await record_price_sanity_counters(
        db_session,
        ParseStats(inserted=1, llm_empty_with_tokens=2, regex_fallback_rows=1),
    )
    await record_lookup_misses(
        db_session,
        MockTelegramClient(),
        [
            (object(), Reason("sku_not_in_price_list")),
            (object(), Reason("sku_not_in_price_list")),
        ],
    )
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_prices_sanity",
            CallbackData(namespace="admin", action="parser", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    text = _last_text(mock_telegram)
    assert "⚠ без LLM за сегодня" in text
    assert "llm_skipped_price_like_posts: 2" in text
    assert "regex_fallback_rows: 1" in text
    assert "Промахи поиска цены за сегодня" in text
    assert "sku_not_in_price_list: 2" in text


@pytest.mark.asyncio
async def test_parser_channels_tab_shows_status_and_binding(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_channel_supplier: Supplier,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[parser_client.ParserChannel]:
        return [
            parser_client.ParserChannel(
                id=1,
                channel_id=seed_channel_supplier.price_channel_id,
                username="@channel_prices",
                title="Channel Prices",
                status="active",
                is_active=True,
            ),
            parser_client.ParserChannel(
                id=2,
                channel_id=-100999,
                username="@other",
                title="Other",
                status="failed",
                is_active=True,
                error_text="channel not accessible",
            ),
            parser_client.ParserChannel(
                id=3,
                channel_id=-100444,
                username="@deleted",
                title="Deleted",
                status="failed",
                is_active=False,
                error_text="deleted_by_admin",
            ),
        ]

    async def _ready(**_kwargs):
        return False, {"status": "degraded", "reasons": ["no_listener"]}

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "fetch_parser_ready", _ready)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_channels",
            CallbackData(namespace="admin", action="parser", arg=1),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    text = _last_text(mock_telegram)
    assert "Парсер — Каналы и статус" in text
    assert "✅ Channel Prices" in text
    assert "❌ Other (channel not accessible" in text
    assert "Deleted" not in text
    assert "deleted_by_admin" not in text
    assert "не привязан" in text
    assert "Парсер НЕ готов" in text
    assert "Причины: no_listener" in text


@pytest.mark.asyncio
async def test_parser_tab_error_screen_offers_retry(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[parser_client.ParserChannel]:
        raise parser_client.ParserClientError("parser_http_401:unauthorized")

    monkeypatch.setattr(parser_client, "list_channels", _list)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_err",
            CallbackData(namespace="admin", action="parser", arg=1),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    assert "Парсер недоступен" in _last_text(mock_telegram)
    assert "🔄 Повторить" in _button_labels(_last_markup(mock_telegram))


@pytest.mark.asyncio
async def test_parser_run_does_not_start_job_twice(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    from app import jobs
    from app.telegram import jobs_router

    calls: list[int] = []

    @asynccontextmanager
    async def _lock_busy(*_args: object, **_kwargs: object):
        yield False

    async def _runner(*_args, **_kwargs) -> dict:
        calls.append(1)
        return {"status": "ok"}

    monkeypatch.setattr(jobs_router, "job_connection_lock", _lock_busy)
    monkeypatch.setattr(jobs, "run_morning_price", _runner)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_run_busy",
            CallbackData(namespace="admin", action="parser_run", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await _wait_manual_morning_price()

    assert calls == []
    assert "Запущено. Забираю 3 последних сообщения" in mock_telegram.edited[-1][2]
    assert "минимум между каналами" in mock_telegram.edited[-1][2]
    assert "уже выполняется" in _last_text(mock_telegram)


@pytest.mark.asyncio
async def test_parser_run_reports_result(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    from app import jobs
    from app.telegram import jobs_router

    calls: list[int] = []

    @asynccontextmanager
    async def _lock_free(*_args: object, **_kwargs: object):
        yield True

    async def _runner(*_args, **_kwargs) -> dict:
        calls.append(1)
        return {"status": "ok", "items": 3, "raw_prices_new": 1, "draft_id": 42}

    monkeypatch.setattr(jobs_router, "job_connection_lock", _lock_free)
    monkeypatch.setattr(jobs, "run_morning_price", _runner)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_run",
            CallbackData(namespace="admin", action="parser_run", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    await _wait_manual_morning_price()

    assert len(calls) == 1
    assert "Запущено. Забираю 3 последних сообщения" in mock_telegram.edited[-1][2]
    assert "минимум между каналами" in mock_telegram.edited[-1][2]
    text = _last_text(mock_telegram)
    assert "позиций 3" in text
    assert "черновик #42" in text


@pytest.mark.asyncio
async def test_parser_run_returns_before_job_finishes(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка не ждёт прайс: ответ уходит, пока джоб ещё стоит на паузе."""
    from contextlib import asynccontextmanager

    from app import jobs
    from app.telegram import jobs_router

    release = asyncio.Event()

    @asynccontextmanager
    async def _lock_free(*_args: object, **_kwargs: object):
        yield True

    async def _runner(*_args, **_kwargs) -> dict:
        await release.wait()
        return {"status": "ok", "items": 0, "raw_prices_new": 0, "draft_id": None}

    monkeypatch.setattr(jobs_router, "job_connection_lock", _lock_free)
    monkeypatch.setattr(jobs, "run_morning_price", _runner)

    resp = await asyncio.wait_for(
        webhook_client.post(
            "/telegram/webhook",
            json=_callback_payload(
                OWNER_TG_ID,
                "cb_parser_run_async",
                CallbackData(namespace="admin", action="parser_run", arg=0),
            ),
            headers=webhook_headers,
        ),
        timeout=3,
    )
    assert resp.json()["status"] == "ok"
    assert "Запущено. Забираю 3 последних сообщения" in mock_telegram.edited[-1][2]
    assert "минимум между каналами" in mock_telegram.edited[-1][2]
    assert not any("Готово:" in text for _chat, text, _markup in mock_telegram.sent)

    release.set()
    await _wait_manual_morning_price()


@pytest.mark.asyncio
async def test_manual_morning_price_uses_scheduler_session_and_timeout(
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.handlers import admin_menu
    from app.telegram.client import set_telegram_client

    seen: dict[str, object] = {}

    class _Session:
        async def commit(self) -> None:
            seen["committed"] = True

    class _Scope:
        async def __aenter__(self) -> _Session:
            session = _Session()
            seen["session"] = session
            return session

        async def __aexit__(self, *_exc: object) -> bool:
            return False

    def _factory():
        return lambda: _Scope()

    async def _locked(session, name, runner):  # noqa: ANN001
        seen["locked_session"] = session
        seen["lock_name"] = name
        assert runner is not None
        return {"status": "ok", "items": 2, "raw_prices_new": 1, "draft_id": 7}

    real_wait = asyncio.wait_for

    async def _wait(awaitable, timeout):  # noqa: ANN001
        seen["timeout"] = timeout
        return await real_wait(awaitable, timeout)

    set_telegram_client(mock_telegram)
    monkeypatch.setattr("app.db.session.get_scheduler_session_factory", _factory)
    monkeypatch.setattr("app.telegram.jobs_router._run_locked", _locked)
    monkeypatch.setattr(admin_menu.asyncio, "wait_for", _wait)

    try:
        await admin_menu._finish_manual_morning_price(OWNER_TG_ID)
    finally:
        set_telegram_client(None)

    assert seen["timeout"] == 1800.0
    assert seen["lock_name"] == "morning-price"
    assert seen["locked_session"] is seen["session"]
    assert seen["committed"] is True
    assert "позиций 2" in _last_text(mock_telegram)
    assert "черновик #7" in _last_text(mock_telegram)


@pytest.mark.asyncio
async def test_manual_morning_price_pulls_channel_before_draft(
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from app.handlers import admin_menu
    from app.services import parser_client
    from app.telegram.client import set_telegram_client

    order: list[str] = []

    class _Rows:
        def scalars(self) -> SimpleNamespace:
            return SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(name="лански", price_channel_id=-1001722834216)
                ]
            )

    class _Session:
        async def execute(self, _stmt: object) -> _Rows:
            return _Rows()

        async def commit(self) -> None:
            return None

    class _Scope:
        async def __aenter__(self) -> _Session:
            return _Session()

        async def __aexit__(self, *_exc: object) -> bool:
            return False

    async def _sync(channel_id: int, **kwargs: object) -> str:
        assert kwargs.get("history_limit") == parser_client.MANUAL_CHANNEL_HISTORY_LIMIT
        order.append(f"sync:{channel_id}")
        return "processed"

    async def _price(_session: object, _telegram: object, *, full_history: bool = False) -> dict:
        assert full_history is True
        order.append("price")
        return {"status": "ok", "items": 1, "raw_prices_new": 1, "draft_id": 3}

    async def _locked(session, _name, runner):  # noqa: ANN001
        order.append("locked")
        return await runner(session, mock_telegram)

    set_telegram_client(mock_telegram)
    monkeypatch.setattr("app.db.session.get_scheduler_session_factory", lambda: (lambda: _Scope()))
    monkeypatch.setattr(parser_client, "sync_channel_history", _sync)
    monkeypatch.setattr("app.jobs.run_morning_price", _price)
    monkeypatch.setattr("app.telegram.jobs_router._run_locked", _locked)
    try:
        await admin_menu._finish_manual_morning_price(OWNER_TG_ID)
    finally:
        set_telegram_client(None)

    assert order == ["locked", "sync:-1001722834216", "price"]
    text = _last_text(mock_telegram)
    assert "Последние сообщения канала забраны." in text
    assert "черновик #3" in text


@pytest.mark.asyncio
async def test_manual_morning_price_skips_draft_when_backfill_incomplete(
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from app.handlers import admin_menu
    from app.services import parser_client
    from app.telegram.client import set_telegram_client

    price_called = False

    class _Rows:
        def scalars(self) -> SimpleNamespace:
            return SimpleNamespace(
                all=lambda: [
                    SimpleNamespace(name="лански", price_channel_id=-1001722834216)
                ]
            )

    class _Session:
        async def execute(self, _stmt: object) -> _Rows:
            return _Rows()

        async def commit(self) -> None:
            return None

    class _Scope:
        async def __aenter__(self) -> _Session:
            return _Session()

        async def __aexit__(self, *_exc: object) -> bool:
            return False

    async def _sync(channel_id: int, **kwargs: object) -> str:
        return "processing"

    async def _price(*_args: object, **_kwargs: object) -> dict:
        nonlocal price_called
        price_called = True
        return {"status": "ok", "draft_id": 1}

    async def _locked(session, _name, runner):  # noqa: ANN001
        return await runner(session, mock_telegram)

    set_telegram_client(mock_telegram)
    monkeypatch.setattr("app.db.session.get_scheduler_session_factory", lambda: (lambda: _Scope()))
    monkeypatch.setattr(parser_client, "sync_channel_history", _sync)
    monkeypatch.setattr("app.jobs.run_morning_price", _price)
    monkeypatch.setattr("app.telegram.jobs_router._run_locked", _locked)
    try:
        await admin_menu._finish_manual_morning_price(OWNER_TG_ID)
    finally:
        set_telegram_client(None)

    assert price_called is False
    text = _last_text(mock_telegram)
    assert "черновик не создан" in text


@pytest.mark.asyncio
async def test_parser_prices_tab_hides_draft_and_empty_reasons(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    mock_telegram,
) -> None:
    from app.db.models import PriceListDraft
    from app.services import app_settings_service
    from app.services.parser_diagnostics import _ALERT_KEY_PREFIX

    db_session.add(
        PriceListDraft(
            items=[{"title": "старый", "our_price": "100.00"}],
            generated_at=datetime.now(UTC) - timedelta(days=2),
        )
    )
    await app_settings_service.set_setting(
        db_session,
        f"{_ALERT_KEY_PREFIX}posts_empty",
        datetime.now(UTC).isoformat(),
    )
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_old_draft",
            CallbackData(namespace="admin", action="parser", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    text = _last_text(mock_telegram)
    assert "Сегодня черновика нет." not in text
    assert "Черновик #" not in text
    assert "Почему прайс пуст" not in text
    assert "парсер не отдал ни одного поста" not in text


@pytest.mark.asyncio
async def test_parser_screen_clips_long_title_and_ready_reasons(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    db_session: AsyncSession,
    seed_owner: Owner,
    seed_channel_supplier: Supplier,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from decimal import Decimal

    from app.db.models import ParsedItem, RawPrice
    from app.handlers.admin_menu import _PARSER_LINE_LIMIT, _PARSER_READY_REASON_LIMIT

    raw = RawPrice(
        supplier_id=seed_channel_supplier.id,
        text="long model",
        content_hash="parser-screen-long-model",
        source="channel_post",
        received_at=datetime.now(UTC),
    )
    db_session.add(raw)
    await db_session.flush()
    db_session.add(
        ParsedItem(
            raw_price_id=raw.id,
            sku_key="long-model",
            model="M" * 400,
            price=Decimal("100.00"),
            currency="RUB",
        )
    )
    await db_session.flush()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_long_title",
            CallbackData(namespace="admin", action="parser", arg=0),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    text = _last_text(mock_telegram)
    assert "M" * (_PARSER_LINE_LIMIT + 1) not in text
    assert "…" in text
    assert "100 ₽" in text

    long_reasons = [f"reason-{index}-" + ("R" * 80) for index in range(5)]

    async def _list() -> list[parser_client.ParserChannel]:
        return []

    async def _ready(**_kwargs):
        return False, {"reasons": long_reasons}

    monkeypatch.setattr(parser_client, "list_channels", _list)
    monkeypatch.setattr(parser_client, "fetch_parser_ready", _ready)

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_parser_long_reasons",
            CallbackData(namespace="admin", action="parser", arg=1),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"
    channels = _last_text(mock_telegram)
    assert "reason-0-" in channels
    assert "reason-3-" not in channels
    reason_line = next(line for line in channels.splitlines() if line.startswith("Причины:"))
    assert len(reason_line) <= len("Причины: ") + _PARSER_READY_REASON_LIMIT + 1




@pytest.mark.asyncio
async def test_add_rule_for_family_covered_model_opens_existing_rule(
    db_session: AsyncSession,
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner: Owner,
    seed_markup_rules: list,
    mock_telegram,
) -> None:
    from app.db.models import MarkupRule
    from app.services.markup_service import invalidate_markup_rules_cache

    invalidate_markup_rules_cache()

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_mk_add_covered",
            CallbackData(namespace="admin", action="mk_add"),
        ),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=901, text="iPhone 16"),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    resp = await webhook_client.post(
        "/telegram/webhook",
        json=_owner_text_payload(OWNER_TG_ID, update_id=902, text="1500"),
        headers=webhook_headers,
    )
    assert resp.json()["status"] == "ok"

    created = await db_session.scalar(
        select(MarkupRule).where(MarkupRule.rule_key == "custom_iphone_16")
    )
    assert created is None

    dialog = await db_session.get(AdminDialog, OWNER_TG_ID)
    assert dialog is None

    texts = " ".join(str(item[1]) for item in mock_telegram.sent)
    assert "наценка уже выбрана" in texts
    assert "iPhone 13–16 — 500 ₽" in texts


@pytest.mark.asyncio
async def test_send_or_edit_not_modified_keeps_message_in_place() -> None:
    from app.handlers.admin_menu import _send_or_edit
    from app.telegram.client import TelegramSendError
    from tests.conftest import MockTelegramClient

    class NotModifiedClient(MockTelegramClient):
        async def edit_message_text(
            self,
            chat_id: int,
            message_id: int,
            text: str,
            *,
            parse_mode: str | None = None,
            reply_markup: dict | None = None,
        ) -> None:
            raise TelegramSendError("Bad Request: message is not modified")

    telegram = NotModifiedClient()
    await _send_or_edit(
        telegram, chat_id=1, text="тот же текст", message_id=55, markup=None
    )
    assert telegram.sent == []
    assert telegram.edited == []

    class EditMissingClient(MockTelegramClient):
        async def edit_message_text(
            self,
            chat_id: int,
            message_id: int,
            text: str,
            *,
            parse_mode: str | None = None,
            reply_markup: dict | None = None,
        ) -> None:
            raise TelegramSendError("Bad Request: message to edit not found")

    fallback = EditMissingClient()
    await _send_or_edit(
        fallback, chat_id=1, text="новый текст", message_id=55, markup=None
    )
    assert len(fallback.sent) == 1
