"""Explicit group permissions: HTTP grants, revocation, persistence and staff DTOs."""

from __future__ import annotations

# Imported pytest fixtures are intentionally reused as test parameter names.
# ruff: noqa: F811
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    AdminAuditLog,
    ClientGroup,
    ClientGroupAssignment,
    ClientGroupMessage,
    Employee,
    MiniAppSubmission,
    Request,
    Supplier,
    TelegramOutbox,
)
from app.main import app
from app.miniapp import auth
from app.miniapp.principal import DENIED
from app.miniapp.routes import requests as request_routes
from app.services import request_service
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    assign_group,
    login,
    make_request,
    miniapp_client,  # noqa: F401
    spy_through,
)

pytestmark = pytest.mark.asyncio
SOURCE_TEXT = "iPhone 17 256GB Black"


async def _assigned_group_ids(session: AsyncSession, employee_id: int) -> set[int]:
    return set(await session.scalars(
        select(ClientGroupAssignment.client_group_id).where(
            ClientGroupAssignment.employee_id == employee_id
        )
    ))


async def _assignment_audits(
    session: AsyncSession, employee_id: int
) -> list[AdminAuditLog]:
    return list(await session.scalars(
        select(AdminAuditLog).where(
            AdminAuditLog.action == "miniapp_employee_groups",
            AdminAuditLog.entity_type == "employee",
            AdminAuditLog.entity_id == str(employee_id),
        ).order_by(AdminAuditLog.id)
    ))


async def test_owner_grant_and_revoke_apply_to_existing_employee_cookie(
    miniapp_client, db_session, seed_employee, seed_owner, seed_client_group,
    rfq_off, mock_llm, mock_telegram, monkeypatch,
) -> None:
    # Exercise the real request service without external LLM/price/supplier calls.
    monkeypatch.setattr(request_service, "get_llm_client", lambda: mock_llm)
    monkeypatch.setattr(get_settings(), "price_list_instant_answer_enabled", False)
    create = spy_through(monkeypatch, request_routes, "create_request")
    employee_id = seed_employee.id
    group_id, chat_id = seed_client_group.id, seed_client_group.chat_id
    await db_session.commit()  # denied create later rolls its transaction back
    await login(miniapp_client, EMPLOYEE_TG_ID)
    employee_cookie = miniapp_client.cookies.get(auth.COOKIE_NAME)
    assert employee_cookie
    messages_url = f"/miniapp/conversations/{chat_id}/messages"
    assignments_url = f"/miniapp/employees/{employee_id}/groups"
    assert (await miniapp_client.get("/miniapp/groups")).json()["items"] == []
    assert (await miniapp_client.get(messages_url)).status_code == 403

    # A separate owner cookie changes permissions while the employee stays logged in.
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url=miniapp_client.base_url
    ) as owner_client:
        await login(owner_client, OWNER_TG_ID)
        granted = await owner_client.put(assignments_url, json={"chat_ids": [chat_id]})
        assert granted.status_code == 200, granted.text
        assert granted.json()["chat_ids"] == [chat_id]
        assert await _assigned_group_ids(db_session, employee_id) == {group_id}

        groups = await miniapp_client.get("/miniapp/groups")
        assert groups.status_code == 200
        assert [row["chat_id"] for row in groups.json()["items"]] == [chat_id]
        conversations = await miniapp_client.get("/miniapp/conversations")
        assert conversations.status_code == 200
        assert [row["chat_id"] for row in conversations.json()["items"]] == [chat_id]
        feed = await miniapp_client.get(messages_url)
        assert feed.status_code == 200 and feed.json()["items"] == []
        reply_body = {"text": "Ответ назначенного сотрудника", "dedupe_key": "before-revoke"}
        sent = await miniapp_client.post(messages_url, json=reply_body)
        assert sent.status_code == 200, sent.text
        assert sent.json()["message"]["delivery_status"] == "pending"
        reply_id = sent.json()["message"]["id"]
        created = await miniapp_client.post("/miniapp/requests", json={
            "source_text": SOURCE_TEXT,
            "group_chat_id": chat_id,
            "idempotency_key": "before-revoke",
        })
        assert created.status_code == 200, created.text
        request_id = created.json()["request_id"]
        saved = await db_session.get(Request, request_id)
        assert saved.employee_id == employee_id and saved.group_chat_id == chat_id
        assert len(create.calls) == 1

        revoked = await owner_client.put(assignments_url, json={"chat_ids": []})
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["chat_ids"] == []
        assert await _assigned_group_ids(db_session, employee_id) == set()
        owner_view = await owner_client.get(assignments_url)
        assert owner_view.status_code == 200
        assert all(not row["assigned"] for row in owner_view.json()["items"])

    assert miniapp_client.cookies.get(auth.COOKIE_NAME) == employee_cookie
    assert (await miniapp_client.get("/miniapp/me")).status_code == 200
    for path in ("/miniapp/groups", "/miniapp/conversations"):
        response = await miniapp_client.get(path)
        assert response.status_code == 200 and response.json()["items"] == []
    assert (await miniapp_client.get(messages_url)).status_code == 403
    # Even a replayed reply key must not bypass the fresh permission check.
    for key in ("before-revoke", "after-revoke"):
        blocked = await miniapp_client.post(
            messages_url, json={**reply_body, "dedupe_key": key}
        )
        assert blocked.status_code == 403
    blocked = await miniapp_client.post("/miniapp/requests", json={
        "source_text": SOURCE_TEXT,
        "group_chat_id": chat_id,
        "idempotency_key": "after-revoke",
    })
    assert blocked.status_code == 403
    assert len(create.calls) == 1
    assert list(await db_session.scalars(select(Request.id))) == [request_id]
    assert list(await db_session.scalars(select(MiniAppSubmission.idempotency_key))) == [
        "before-revoke"
    ]
    assert list(await db_session.scalars(select(ClientGroupMessage.id))) == [reply_id]
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 1
    # Мини-апп зовёт тот же сервис, что и бот: группа клиента получает принятие и
    # промах. Поставщику при выключенном RFQ не уходит ничего.
    assert mock_telegram.sent == [
        (chat_id, "Запрос принят", None),
        (chat_id, "Цены в прайсе нет", None),
    ]
    audits = await _assignment_audits(db_session, employee_id)
    assert len(audits) == 2
    assert [row.actor_telegram_id for row in audits] == [OWNER_TG_ID, OWNER_TG_ID]
    # Audit sanitization represents list entries as strings.
    assert [row.previous_state["chat_ids"] for row in audits] == [[], [str(chat_id)]]
    assert [row.new_state["chat_ids"] for row in audits] == [[str(chat_id)], []]


async def test_owner_replaces_assignment_set_persists_and_audits_only_target_employee(
    miniapp_client, db_session, seed_employee, seed_owner, seed_client_group, monkeypatch,
) -> None:
    other = Employee(telegram_id=910200101, name="Other employee", active=True)
    replacement = ClientGroup(chat_id=-1910200101, title="Replacement", active=True)
    archived = ClientGroup(chat_id=-1910200102, title="Archived", active=False)
    db_session.add_all([other, replacement, archived])
    await db_session.flush()
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await assign_group(db_session, other.id, seed_client_group.id)
    await db_session.commit()
    await login(miniapp_client, OWNER_TG_ID)
    path = f"/miniapp/employees/{seed_employee.id}/groups"
    before = await miniapp_client.get(path)
    assert before.status_code == 200
    assert {row["chat_id"]: row["assigned"] for row in before.json()["items"]} == {
        seed_client_group.chat_id: True, replacement.chat_id: False, archived.chat_id: False,
    }

    commits = spy_through(monkeypatch, db_session, "commit")
    selected = sorted([replacement.chat_id, archived.chat_id])
    response = await miniapp_client.put(path, json={
        "chat_ids": [replacement.chat_id, archived.chat_id, replacement.chat_id]
    })
    assert response.status_code == 200, response.text
    assert response.json()["chat_ids"] == selected
    assert len(commits.calls) == 1
    assert await _assigned_group_ids(db_session, seed_employee.id) == {
        replacement.id, archived.id,
    }
    assert await _assigned_group_ids(db_session, other.id) == {seed_client_group.id}
    after = await miniapp_client.get(path)
    assert after.status_code == 200
    by_chat = {row["chat_id"]: row for row in after.json()["items"]}
    assert {chat: row["assigned"] for chat, row in by_chat.items()} == {
        seed_client_group.chat_id: False, replacement.chat_id: True, archived.chat_id: True,
    }
    assert by_chat[archived.chat_id]["active"] is False
    audits = await _assignment_audits(db_session, seed_employee.id)
    assert len(audits) == 1
    assert audits[0].actor_telegram_id == OWNER_TG_ID
    assert audits[0].previous_state["chat_ids"] == [str(seed_client_group.chat_id)]
    assert audits[0].new_state["chat_ids"] == [str(chat_id) for chat_id in selected]
    assert await _assignment_audits(db_session, other.id) == []
    assert await db_session.scalar(select(func.count()).select_from(Request)) == 0


@pytest.mark.parametrize(("failure", "expected_status"), [
    ("unknown_employee", 404),
    ("unknown_group", 422),
    ("malformed_chat_id", 422),
])
async def test_invalid_assignment_update_keeps_previous_set_without_partial_replacement(
    miniapp_client, db_session, seed_employee, seed_owner, seed_client_group,
    failure, expected_status,
) -> None:
    replacement = ClientGroup(chat_id=-1910200103, title="Valid replacement", active=True)
    db_session.add(replacement)
    await db_session.flush()
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    employee_id, group_id = seed_employee.id, seed_client_group.id
    original_chat_id = seed_client_group.chat_id
    chat_ids = [replacement.chat_id]
    target_id = employee_id
    if failure == "unknown_employee":
        target_id = employee_id + 1_000_000
        assert await db_session.get(Employee, target_id) is None
    elif failure == "unknown_group":
        chat_ids.append(-1999999999999)
    else:
        chat_ids.append("not-a-chat-id")
    await db_session.commit()
    await login(miniapp_client, OWNER_TG_ID)
    audit_before = await db_session.scalar(
        select(func.count()).select_from(AdminAuditLog)
    )
    if failure == "unknown_employee":
        missing = await miniapp_client.get(f"/miniapp/employees/{target_id}/groups")
        assert missing.status_code == 404
    response = await miniapp_client.put(
        f"/miniapp/employees/{target_id}/groups", json={"chat_ids": chat_ids}
    )
    assert response.status_code == expected_status, response.text
    assert await _assigned_group_ids(db_session, employee_id) == {group_id}
    assert await db_session.scalar(select(func.count()).select_from(ClientGroupAssignment)) == 1
    current = await miniapp_client.get(f"/miniapp/employees/{employee_id}/groups")
    assert current.status_code == 200
    assert {row["chat_id"] for row in current.json()["items"] if row["assigned"]} == {
        original_chat_id
    }
    assert await db_session.scalar(select(func.count()).select_from(AdminAuditLog)) == audit_before


@pytest.mark.parametrize("target", ["self", "other", "missing"])
async def test_employee_cannot_read_or_replace_group_permissions(
    miniapp_client, db_session, seed_employee, seed_client_group, target,
) -> None:
    other = Employee(telegram_id=910200102, name="Other employee", active=True)
    extra = ClientGroup(chat_id=-1910200104, title="Not assigned", active=True)
    db_session.add_all([other, extra])
    await db_session.flush()
    employee_id, other_id = seed_employee.id, other.id
    group_id, extra_chat_id = seed_client_group.id, extra.chat_id
    await assign_group(db_session, employee_id, group_id)
    await assign_group(db_session, other_id, group_id)
    await db_session.commit()
    target_id = {"self": employee_id, "other": other_id, "missing": other_id + 1_000_000}[target]
    await login(miniapp_client, EMPLOYEE_TG_ID)
    audit_before = await db_session.scalar(
        select(func.count()).select_from(AdminAuditLog)
    )
    path = f"/miniapp/employees/{target_id}/groups"
    response = await miniapp_client.get(path)
    assert response.status_code == 403 and response.json()["detail"] == DENIED
    for chat_ids in ([], [extra_chat_id]):
        response = await miniapp_client.put(path, json={"chat_ids": chat_ids})
        assert response.status_code == 403 and response.json()["detail"] == DENIED
    assert await _assigned_group_ids(db_session, employee_id) == {group_id}
    assert await _assigned_group_ids(db_session, other_id) == {group_id}
    assert await db_session.scalar(select(func.count()).select_from(AdminAuditLog)) == audit_before


@pytest.mark.parametrize("with_own_request", [False, True])
async def test_foreign_assignment_and_own_history_do_not_allow_create_or_transcript(
    miniapp_client, db_session, seed_employee, seed_client_group,
    mock_telegram, monkeypatch, with_own_request,
) -> None:
    other = Employee(telegram_id=910200103, name="Assigned employee", active=True)
    db_session.add(other)
    await db_session.flush()
    employee_id, other_id = seed_employee.id, other.id
    group_id, chat_id = seed_client_group.id, seed_client_group.chat_id
    await assign_group(db_session, other_id, group_id)
    existing_ids = []
    if with_own_request:
        existing = await make_request(db_session, employee_id=employee_id, group_chat_id=chat_id)
        existing_ids.append(existing.id)
    await db_session.commit()  # a rejected create must not erase our fixture history
    create = AsyncMock(side_effect=AssertionError("Unassigned create reached the service"))
    monkeypatch.setattr(request_routes, "create_request", create)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    for path in ("/miniapp/groups", "/miniapp/conversations"):
        response = await miniapp_client.get(path)
        assert response.status_code == 200 and response.json()["items"] == []
    path = f"/miniapp/conversations/{chat_id}/messages"
    assert (await miniapp_client.get(path)).status_code == 403
    response = await miniapp_client.post(path, json={"text": "Forbidden", "dedupe_key": "foreign"})
    assert response.status_code == 403
    response = await miniapp_client.post("/miniapp/requests", json={
        "source_text": SOURCE_TEXT,
        "group_chat_id": chat_id,
        "idempotency_key": "unassigned-create",
    })
    assert response.status_code == 403, response.text
    create.assert_not_awaited()
    assert list(await db_session.scalars(select(Request.id))) == existing_ids
    assert await db_session.scalar(select(func.count()).select_from(MiniAppSubmission)) == 0
    assert await db_session.scalar(select(func.count()).select_from(ClientGroupMessage)) == 0
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
    assert await _assigned_group_ids(db_session, employee_id) == set()
    assert await _assigned_group_ids(db_session, other_id) == {group_id}
    assert mock_telegram.sent == []


@pytest.mark.parametrize("owner_also_employee", [False, True])
async def test_owner_create_requires_selected_employee_but_not_group_assignment(
    miniapp_client, db_session, seed_employee, seed_owner, seed_client_group,
    rfq_off, mock_llm, mock_telegram, monkeypatch, owner_also_employee,
) -> None:
    monkeypatch.setattr(request_service, "get_llm_client", lambda: mock_llm)
    monkeypatch.setattr(get_settings(), "price_list_instant_answer_enabled", False)
    group = ClientGroup(chat_id=-1910200105, title="Another active group", active=True)
    db_session.add(group)
    if owner_also_employee:
        db_session.add(Employee(telegram_id=OWNER_TG_ID, name="Owner employee record", active=True))
    await db_session.flush()
    employee_id, chat_id = seed_employee.id, group.chat_id
    employee_count = await db_session.scalar(select(func.count()).select_from(Employee))
    await db_session.commit()
    profile = await login(miniapp_client, OWNER_TG_ID)
    assert profile["role"] == "owner" and profile["employee_id"] is None
    body = {
        "source_text": SOURCE_TEXT,
        "group_chat_id": chat_id,
        "idempotency_key": "owner-create",
    }
    missing_employee = await miniapp_client.post("/miniapp/requests", json=body)
    assert missing_employee.status_code == 403
    assert await db_session.scalar(select(func.count()).select_from(Request)) == 0
    assert await db_session.scalar(select(func.count()).select_from(MiniAppSubmission)) == 0
    # The rejected key is reusable; neither owner nor selected employee needs an assignment.
    response = await miniapp_client.post(
        "/miniapp/requests", json={**body, "employee_id": employee_id}
    )
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == "requests"
    request_id = response.json()["request_id"]
    saved = await db_session.get(Request, request_id)
    assert saved.employee_id == employee_id and saved.group_chat_id == chat_id
    assert await db_session.scalar(select(func.count()).select_from(Employee)) == employee_count
    assert await db_session.scalar(select(func.count()).select_from(ClientGroupAssignment)) == 0
    submission = (await db_session.scalars(select(MiniAppSubmission))).one()
    assert submission.actor_telegram_id == OWNER_TG_ID
    assert submission.response_json["request_id"] == request_id
    assert (await miniapp_client.get("/miniapp/me")).json()["employee_id"] is None
    # Принятие и промах уходят в группу клиента (то же правило, что у бота);
    # ни одного сообщения поставщику при выключенном RFQ.
    assert mock_telegram.sent == [
        (chat_id, "Запрос принят", None),
        (chat_id, "Цены в прайсе нет", None),
    ]


async def test_employee_supplier_picker_is_active_only_and_minimal_owner_keeps_details(
    miniapp_client, db_session, seed_employee, seed_owner, seed_suppliers,
) -> None:
    supplier = seed_suppliers[0]
    supplier.price_channel_username = "@private_supplier_prices"
    supplier.price_channel_id = -1990200101
    supplier.last_price_sync_at = datetime.now(UTC)
    supplier.rfq_enabled = False
    await db_session.flush()
    assert (await miniapp_client.get("/miniapp/suppliers")).status_code == 403
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.get("/miniapp/suppliers")
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"items"}
    assert {row["id"]: row for row in response.json()["items"]} == {
        row.id: {"id": row.id, "name": row.name, "active": True}
        for row in seed_suppliers if row.active
    }
    assert all(set(row) == {"id", "name", "active"} for row in response.json()["items"])
    assert "private_supplier_prices" not in response.text
    for row in seed_suppliers:
        assert str(row.telegram_id) not in response.text
    for path, body in (
        ("/miniapp/suppliers", {"name": "Forbidden", "telegram_id": 910200104}),
        (f"/miniapp/suppliers/{supplier.id}/toggle", None),
    ):
        blocked = await miniapp_client.post(path, json=body)
        assert blocked.status_code == 403
    assert await db_session.scalar(select(func.count()).select_from(Supplier)) == len(seed_suppliers)
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.get("/miniapp/suppliers")
    assert response.status_code == 200
    by_id = {row["id"]: row for row in response.json()["items"]}
    assert set(by_id) == {row.id for row in seed_suppliers}
    for row in seed_suppliers:
        assert by_id[row.id]["telegram_id"] == row.telegram_id
        assert by_id[row.id]["active"] is row.active
        assert by_id[row.id]["dm_ok"] is row.dm_ok
        assert by_id[row.id]["rfq_enabled"] is row.rfq_enabled
    assert by_id[supplier.id]["price_channel_username"] == "@private_supplier_prices"
    assert by_id[supplier.id]["last_price_sync_at"] is not None
