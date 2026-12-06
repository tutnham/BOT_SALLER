"""Транскрипт клиентских бесед: повтор не порождает вторую строку.

Два уровня идемпотентности: ``update_log`` на стороне вебхука и частичный
уникальный индекс ``(chat_id, tg_message_id)`` на стороне самой таблицы. Исходящее
сообщение дедуплицируется по ``dedupe_key`` — второй вызов той же операции не должен
ещё раз написать клиенту.
"""

from __future__ import annotations

# Imported pytest fixtures are intentionally reused as test parameter names.
# ruff: noqa: F811
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db.models import (
    AdminAuditLog,
    ClientGroup,
    ClientGroupMessage,
    ClientGroupRead,
    Employee,
    Owner,
    SupplierChat,
    TelegramOutbox,
)
from app.services import client_transcript_service as transcript
from app.services.outbox_service import process_outbox_batch
from app.telegram import webhook_router
from app.telegram.client import (
    TelegramClient,
    TelegramSendError,
    outbox_delivery_context,
)
from tests.conftest import next_tg_update_id
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    STRANGER_TG_ID,
    assign_group,
    login,
    make_request,
    miniapp_client,  # noqa: F401
    miniapp_on,  # noqa: F401
)

WEBHOOK_HEADERS = {"X-Telegram-Bot-Api-Secret-Token": "test-telegram-webhook-secret"}


def _group_message_update(
    *, update_id: int, message_id: int, from_id: int, chat_id: int, text: str
) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": message_id,
            "from": {"id": from_id, "first_name": "Client"},
            "chat": {"id": chat_id, "type": "supergroup"},
            "text": text,
        },
    }


async def _post_update(client: AsyncClient, payload: dict) -> str:
    response = await client.post("/telegram/webhook", json=payload, headers=WEBHOOK_HEADERS)
    assert response.status_code == 200, response.text
    return str(response.json()["status"])


async def _rows(session: AsyncSession, chat_id: int) -> list[ClientGroupMessage]:
    result = await session.execute(
        select(ClientGroupMessage)
        .where(ClientGroupMessage.chat_id == chat_id)
        .order_by(ClientGroupMessage.id)
    )
    return list(result.scalars().all())


@pytest.mark.asyncio
async def test_client_group_text_is_transcribed_once(
    webhook_client: AsyncClient,
    db_session: AsyncSession,
    miniapp_on: None,  # noqa: F811
    seed_group_chat_id: int,
) -> None:
    update_id = next_tg_update_id()
    status = await _post_update(
        webhook_client,
        _group_message_update(
            update_id=update_id,
            message_id=770_001,
            from_id=STRANGER_TG_ID,
            chat_id=seed_group_chat_id,
            text="Подскажите цену на iPhone 17 256GB",
        ),
    )
    assert status == "ignored"
    rows = await _rows(db_session, seed_group_chat_id)
    assert len(rows) == 1
    assert rows[0].direction == "inbound"
    assert rows[0].text == "Подскажите цену на iPhone 17 256GB"
    assert rows[0].from_telegram_id == STRANGER_TG_ID
    assert rows[0].tg_message_id == 770_001


@pytest.mark.asyncio
async def test_replayed_update_id_adds_no_second_row(
    webhook_client: AsyncClient,
    db_session: AsyncSession,
    miniapp_on: None,  # noqa: F811
    seed_group_chat_id: int,
) -> None:
    update_id = next_tg_update_id()
    payload = _group_message_update(
        update_id=update_id,
        message_id=770_002,
        from_id=STRANGER_TG_ID,
        chat_id=seed_group_chat_id,
        text="Дубликат апдейта",
    )
    assert await _post_update(webhook_client, payload) == "ignored"
    assert await _post_update(webhook_client, payload) == "duplicate"
    assert len(await _rows(db_session, seed_group_chat_id)) == 1


@pytest.mark.asyncio
async def test_same_tg_message_id_under_new_update_adds_no_row(
    webhook_client: AsyncClient,
    db_session: AsyncSession,
    miniapp_on: None,  # noqa: F811
    seed_group_chat_id: int,
) -> None:
    message_id = 770_003
    for _ in range(2):
        await _post_update(
            webhook_client,
            _group_message_update(
                update_id=next_tg_update_id(),
                message_id=message_id,
                from_id=STRANGER_TG_ID,
                chat_id=seed_group_chat_id,
                text="Тот же message_id, новый update_id",
            ),
        )
    rows = await _rows(db_session, seed_group_chat_id)
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_transcript_hook_off_when_miniapp_disabled(
    webhook_client: AsyncClient,
    db_session: AsyncSession,
    seed_group_chat_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dark launch: выключенный мини-апп не пишет в таблицу вообще."""
    monkeypatch.setattr(get_settings(), "miniapp_enabled", False)
    status = await _post_update(
        webhook_client,
        _group_message_update(
            update_id=next_tg_update_id(),
            message_id=770_004,
            from_id=STRANGER_TG_ID,
            chat_id=seed_group_chat_id,
            text="Сообщение при выключенном флаге",
        ),
    )
    assert status == "ignored"
    assert await _rows(db_session, seed_group_chat_id) == []


@pytest.mark.asyncio
async def test_command_is_transcribed_but_blank_text_is_not(
    webhook_client: AsyncClient,
    db_session: AsyncSession,
    miniapp_on: None,  # noqa: F811
    seed_group_chat_id: int,
) -> None:
    for text, message_id in (("/status", 770_005), ("   ", 770_006)):
        await _post_update(
            webhook_client,
            _group_message_update(
                update_id=next_tg_update_id(),
                message_id=message_id,
                from_id=STRANGER_TG_ID,
                chat_id=seed_group_chat_id,
                text=text,
            ),
        )
    assert [row.text for row in await _rows(db_session, seed_group_chat_id)] == ["/status"]


@pytest.mark.asyncio
async def test_outbound_reply_is_idempotent_and_audited(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    mock_telegram,
    seed_owner: Owner,
    seed_client_group: ClientGroup,
    seed_group_chat_id: int,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    body = {"text": "По вашей позиции цена 85 000 ₽", "dedupe_key": "req-1:client-reply"}

    first = await miniapp_client.post(
        f"/miniapp/conversations/{seed_group_chat_id}/messages", json=body
    )
    assert first.status_code == 200, first.text
    assert first.json()["message"]["delivered"] is False
    assert first.json()["message"]["delivery_status"] == "pending"
    second = await miniapp_client.post(
        f"/miniapp/conversations/{seed_group_chat_id}/messages", json=body
    )
    assert second.status_code == 200, second.text
    assert second.json()["message"]["id"] == first.json()["message"]["id"]

    rows = await _rows(db_session, seed_group_chat_id)
    assert len(rows) == 1
    assert rows[0].direction == "outbound"
    assert rows[0].actor_telegram_id == OWNER_TG_ID
    assert rows[0].tg_message_id is None
    assert mock_telegram.sent == []
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 1
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    await db_session.refresh(rows[0])
    assert rows[0].tg_message_id is not None
    assert len(mock_telegram.sent) == 1
    third = await miniapp_client.post(
        f"/miniapp/conversations/{seed_group_chat_id}/messages", json=body,
    )
    assert third.json()["message"]["delivery_status"] == "sent"
    assert third.json()["message"]["delivered"] is True
    assert third.json()["message"]["actor_name"] == seed_owner.name
    assert len(await _rows(db_session, seed_group_chat_id)) == 1

    audits = await db_session.scalar(
        select(func.count()).select_from(AdminAuditLog).where(
            AdminAuditLog.action == "miniapp_client_reply"
        )
    )
    assert audits == 1


@pytest.mark.asyncio
async def test_new_dedupe_key_sends_again(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    mock_telegram,
    seed_owner: Owner,
    seed_client_group: ClientGroup,
    seed_group_chat_id: int,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    for key in ("reply:1", "reply:2"):
        response = await miniapp_client.post(
            f"/miniapp/conversations/{seed_group_chat_id}/messages",
            json={"text": "Уточнение по заказу", "dedupe_key": key},
        )
        assert response.status_code == 200, response.text
    assert len(await _rows(db_session, seed_group_chat_id)) == 2
    assert mock_telegram.sent == []
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 2
    assert len(mock_telegram.sent) == 2


@pytest.mark.asyncio
async def test_own_request_does_not_grant_access_but_explicit_assignment_does(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee: Employee,
    seed_client_group,
    seed_group_chat_id: int,
) -> None:
    await login(miniapp_client, EMPLOYEE_TG_ID)
    blocked = await miniapp_client.get(
        f"/miniapp/conversations/{seed_group_chat_id}/messages"
    )
    assert blocked.status_code == 403
    assert (await miniapp_client.get("/miniapp/conversations")).json()["items"] == []

    await make_request(session=db_session, employee_id=int(seed_employee.id))
    path = f"/miniapp/conversations/{seed_group_chat_id}/messages"
    assert (await miniapp_client.get(path)).status_code == 403
    denied_reply = await miniapp_client.post(
        path, json={"text": "Нет доступа", "dedupe_key": "own-request-no-access"}
    )
    assert denied_reply.status_code == 403
    assert (await miniapp_client.get("/miniapp/conversations")).json()["items"] == []
    assert await _rows(db_session, seed_group_chat_id) == []
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0

    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    feed = await miniapp_client.get(path)
    assert feed.status_code == 200, feed.text
    listing = (await miniapp_client.get("/miniapp/conversations")).json()["items"]
    assert [row["chat_id"] for row in listing] == [seed_group_chat_id]
    assert listing[0]["active"] is True


@pytest.mark.asyncio
async def test_payload_conflict_and_actor_chat_scoping(
    miniapp_client, db_session, seed_owner, seed_employee, seed_client_group, mock_telegram,
):
    other_chat = seed_client_group.chat_id - 1
    db_session.add(ClientGroup(chat_id=other_chat, title="Other", active=True))
    await db_session.flush()
    await login(miniapp_client, OWNER_TG_ID)
    body = {"text": "Ответ", "dedupe_key": "same-key"}
    path = f"/miniapp/conversations/{seed_client_group.chat_id}/messages"
    first = await miniapp_client.post(path, json=body)
    assert first.status_code == 200
    conflict = await miniapp_client.post(path, json={**body, "text": "Другой ответ"})
    assert conflict.status_code == 409
    other = await miniapp_client.post(f"/miniapp/conversations/{other_chat}/messages", json=body)
    assert other.status_code == 200
    assert other.json()["message"]["id"] != first.json()["message"]["id"]
    await make_request(session=db_session, employee_id=seed_employee.id)
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    employee = await miniapp_client.post(path, json=body)
    assert employee.status_code == 200
    assert employee.json()["message"]["id"] != first.json()["message"]["id"]
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 3
    assert mock_telegram.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_id", [12345, -1999999999999])
async def test_owner_cannot_send_to_unregistered_or_private_chat(
    miniapp_client, db_session, seed_owner, chat_id, mock_telegram,
):
    # Even an accidentally registered positive Telegram id is not a client group.
    if chat_id > 0:
        db_session.add(ClientGroup(chat_id=chat_id, title="Not a group", active=True))
        await db_session.flush()
    await login(miniapp_client, OWNER_TG_ID)
    path = f"/miniapp/conversations/{chat_id}/messages"
    assert (await miniapp_client.get(path)).status_code == 404
    response = await miniapp_client.post(path, json={"text": "Нет", "dedupe_key": "no"})
    assert response.status_code == 404
    assert mock_telegram.sent == []
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0


@pytest.mark.asyncio
async def test_archived_chat_can_be_read_but_not_sent(
    miniapp_client, db_session, seed_owner, seed_client_group, seed_employee,
):
    seed_client_group.active = False
    await make_request(session=db_session, employee_id=seed_employee.id)
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await db_session.flush()
    for tg_id in (OWNER_TG_ID, EMPLOYEE_TG_ID):
        await login(miniapp_client, tg_id)
        path = f"/miniapp/conversations/{seed_client_group.chat_id}/messages"
        feed = await miniapp_client.get(path)
        assert feed.status_code == 200
        assert feed.json()["chat"] == {
            "chat_id": seed_client_group.chat_id, "title": seed_client_group.title,
            "active": False, "closed": False, "suggested_employee_id": seed_employee.id,
        }
        response = await miniapp_client.post(path, json={"text": "Нет", "dedupe_key": "archive"})
        assert response.status_code == 409
        listing = (await miniapp_client.get("/miniapp/conversations")).json()["items"]
        assert listing[0]["title"] == seed_client_group.title
        assert listing[0]["active"] is False


@pytest.mark.asyncio
async def test_employee_scope_is_applied_before_pagination(
    miniapp_client, db_session, seed_employee, seed_client_group,
):
    db_session.add_all([
        ClientGroup(chat_id=-1888000000000 - i, title=f"Hidden {i}", active=True)
        for i in range(55)
    ])
    await make_request(session=db_session, employee_id=seed_employee.id)
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.get("/miniapp/conversations?limit=1&offset=0")
    data = response.json()
    assert data["limit"] == 1 and data["offset"] == 0 and data["has_more"] is False
    assert [row["chat_id"] for row in data["items"]] == [seed_client_group.chat_id]
    assert (await miniapp_client.get("/miniapp/conversations?limit=1&offset=1")).json()["items"] == []
    hidden_path = "/miniapp/conversations/-1888000000000/messages"
    assert (await miniapp_client.get(hidden_path)).status_code == 403
    assert (await miniapp_client.post(hidden_path, json={"text": "Нет", "dedupe_key": "no"})).status_code == 403


@pytest.mark.asyncio
async def test_list_and_message_pagination_have_truthful_metadata(
    miniapp_client, db_session, seed_owner, seed_client_group,
):
    db_session.add(ClientGroup(chat_id=-1777000000000, title="Empty", active=True))
    for index in range(5):
        await transcript.record_client_group_message(
            db_session, chat_id=seed_client_group.chat_id,
            message={"message_id": 100 + index, "from": {"id": STRANGER_TG_ID}},
            text=f"Message {index}",
        )
    await login(miniapp_client, OWNER_TG_ID)
    first = (await miniapp_client.get("/miniapp/conversations?limit=1")).json()
    assert first["has_more"] is True and first["items"][0]["message_count"] == 0
    assert first["items"][0]["title"] == "Empty"
    assert first["items"][0]["last_message"] is None
    second = (await miniapp_client.get("/miniapp/conversations?limit=1&offset=1")).json()
    assert second["has_more"] is False
    assert second["items"][0]["last_message"]["text"] == "Message 4"
    assert second["items"][0]["message_count"] == 5
    path = f"/miniapp/conversations/{seed_client_group.chat_id}/messages"
    seen = []
    cursor = None
    for expected_more in (True, True, False):
        query = f"?limit=2&before_id={cursor}" if cursor else "?limit=2"
        data = (await miniapp_client.get(path + query)).json()
        assert data["has_more"] is expected_more
        assert data["chat"]["title"] == seed_client_group.title
        ids = [item["id"] for item in data["items"]]
        assert ids == sorted(ids)
        for item in data["items"]:
            assert item["sender_telegram_id"] == STRANGER_TG_ID
            assert item["author_name"] == "Клиент"
            assert item["delivery_status"] == "sent" and item["delivered"] is True
        seen.extend(ids)
        cursor = ids[0]
    assert len(seen) == len(set(seen)) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"text": "   ", "dedupe_key": "blank"},
    {"text": "a" * 4097, "dedupe_key": "large"},
    {"text": "ok", "dedupe_key": "   "},
])
async def test_reply_validation(miniapp_client, seed_owner, seed_client_group, body):
    await login(miniapp_client, OWNER_TG_ID)
    response = await miniapp_client.post(
        f"/miniapp/conversations/{seed_client_group.chat_id}/messages", json=body,
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_audit_failure_rolls_back_reply_and_outbox_together(
    db_session, miniapp_on, seed_client_group, monkeypatch,
):
    original = transcript.record_admin_mutation

    async def fail_after_flush(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("audit storage failed")

    monkeypatch.setattr(transcript, "record_admin_mutation", fail_after_flush)
    with pytest.raises(RuntimeError, match="audit storage failed"):
        await transcript.record_outbound_reply(
            db_session, chat_id=seed_client_group.chat_id, text="Atomic",
            actor_telegram_id=OWNER_TG_ID, dedupe_key="atomic",
        )
    assert await _rows(db_session, seed_client_group.chat_id) == []
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
    # Считаем только аудит этой беседы: записи других тестов в этой же БД не показатель.
    assert await db_session.scalar(
        select(func.count())
        .select_from(AdminAuditLog)
        .where(
            AdminAuditLog.entity_type == "client_group",
            AdminAuditLog.entity_id == str(seed_client_group.chat_id),
        )
    ) == 0
    monkeypatch.setattr(transcript, "record_admin_mutation", original)
    await transcript.record_outbound_reply(
        db_session, chat_id=seed_client_group.chat_id, text="Atomic",
        actor_telegram_id=OWNER_TG_ID, dedupe_key="atomic",
    )
    assert len(await _rows(db_session, seed_client_group.chat_id)) == 1


@pytest.mark.asyncio
async def test_inbound_db_failure_is_isolated_by_savepoint(
    db_session, miniapp_on, seed_client_group, monkeypatch,
):
    original = db_session.execute
    failed = False

    async def fail_insert(statement, *args, **kwargs):
        nonlocal failed
        if not failed and getattr(getattr(statement, "table", None), "name", None) == "client_group_messages":
            failed = True
            return await original(sql_text("SELECT 1 / 0"))
        return await original(statement, *args, **kwargs)

    monkeypatch.setattr(db_session, "execute", fail_insert)
    await transcript.record_client_group_message(
        db_session, chat_id=seed_client_group.chat_id,
        message={"message_id": 99, "text": "Failure"},
    )
    assert failed
    assert await db_session.scalar(sql_text("SELECT 42")) == 42
    assert await _rows(db_session, seed_client_group.chat_id) == []
    await transcript.record_client_group_message(
        db_session, chat_id=seed_client_group.chat_id,
        message={"message_id": 100, "text": "Next update"},
    )
    assert len(await _rows(db_session, seed_client_group.chat_id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["command", "reply", "mention", "waiting", "price"])
async def test_transcript_precedes_dispatch(
    db_session, miniapp_on, seed_client_group, seed_owner, monkeypatch, gate,
):
    message = _group_message_update(
        update_id=1, message_id=700, from_id=OWNER_TG_ID,
        chat_id=seed_client_group.chat_id, text="Сообщение",
    )["message"]
    if gate == "command":
        message["text"] = "/status"
    elif gate == "reply":
        message["reply_to_message"] = {"from": {"is_bot": True}}
    elif gate == "mention":
        monkeypatch.setattr(get_settings(), "telegram_bot_username", "test_bot")
        message["text"] = "@test_bot вопрос"
    elif gate == "price":
        message["text"] = "/approve_price 123"
    monkeypatch.setattr(webhook_router, "employee_waiting_text", AsyncMock(return_value=gate == "waiting"))

    async def handler(session, message, **kwargs):
        rows = await _rows(session, seed_client_group.chat_id)
        assert len(rows) == 1 and rows[0].text == message["text"]
        return "captured_before_dispatch"

    monkeypatch.setattr(webhook_router, "handle_employee_message", handler)
    monkeypatch.setattr(webhook_router, "handle_price_command", handler)
    assert await webhook_router._route_message(db_session, message) == "captured_before_dispatch"


@pytest.mark.asyncio
async def test_edited_media_and_caption_update_one_row_without_dispatch(
    webhook_client, db_session, miniapp_on, seed_client_group, monkeypatch,
):
    message = _group_message_update(
        update_id=1, message_id=701, from_id=STRANGER_TG_ID,
        chat_id=seed_client_group.chat_id, text="",
    )["message"]
    message.pop("text")
    message["photo"] = [{"file_id": "DO_NOT_STORE_SECRET"}]
    await _post_update(webhook_client, {"update_id": next_tg_update_id(), "message": message})
    rows = await _rows(db_session, seed_client_group.chat_id)
    assert [row.text for row in rows] == ["[Фото]"]
    message["caption"] = "/status изменённая подпись"
    dispatch = AsyncMock(side_effect=AssertionError("An edit must not redispatch a command"))
    monkeypatch.setattr(webhook_router, "handle_employee_message", dispatch)
    await _post_update(webhook_client, {"update_id": next_tg_update_id(), "edited_message": message})
    await db_session.refresh(rows[0])
    assert rows[0].text == message["caption"]
    assert len(await _rows(db_session, seed_client_group.chat_id)) == 1
    dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_private_supplier_admin_and_disabled_capture_are_excluded(
    db_session, miniapp_on, seed_client_group, seed_suppliers, monkeypatch,
):
    supplier_chat = -1666000000000
    admin_chat = -1666000000001
    private_chat = 166600
    db_session.add_all([
        ClientGroup(chat_id=chat, title="Excluded", active=True)
        for chat in (supplier_chat, admin_chat, private_chat)
    ])
    db_session.add(SupplierChat(
        supplier_id=seed_suppliers[0].id, chat_id=supplier_chat, chat_type="supergroup", active=True,
    ))
    await db_session.flush()
    monkeypatch.setattr(get_settings(), "admin_alert_chat_id", admin_chat)
    for chat in (supplier_chat, admin_chat, private_chat, -1666000000002):
        await transcript.record_client_group_message(
            db_session, chat_id=chat, message={"message_id": 1, "text": "No capture"},
        )
        await transcript.record_delivered_message(db_session, chat_id=chat, tg_message_id=2, text="No capture")
        assert await _rows(db_session, chat) == []
    monkeypatch.setattr(get_settings(), "miniapp_enabled", False)
    await transcript.record_delivered_message(
        db_session, chat_id=seed_client_group.chat_id, tg_message_id=2, text="Disabled",
    )
    assert await _rows(db_session, seed_client_group.chat_id) == []


async def _queue_reply(db_session, chat_id, key="delivery"):
    return await transcript.record_outbound_reply(
        db_session, chat_id=chat_id, text="Delivery test",
        actor_telegram_id=OWNER_TG_ID, dedupe_key=key,
    )


async def _outbox(db_session, chat_id):
    return await db_session.scalar(select(TelegramOutbox).where(TelegramOutbox.chat_id == chat_id))


@pytest.mark.asyncio
async def test_definitive_transient_failure_retries_same_delivery_once(
    db_session, miniapp_on, seed_client_group, mock_telegram, monkeypatch,
):
    row = await _queue_reply(db_session, seed_client_group.chat_id)
    original = mock_telegram.send_message
    monkeypatch.setattr(mock_telegram, "send_message", AsyncMock(side_effect=TelegramSendError("Too Many Requests", status_code=429)))
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    outbox = await _outbox(db_session, seed_client_group.chat_id)
    assert outbox.status == "pending" and outbox.attempts == 1
    repeated = await _queue_reply(db_session, seed_client_group.chat_id)
    assert repeated.id == row.id
    assert (await transcript.transcript_metadata(db_session, [row]))[row.id]["delivery_status"] == "pending"
    monkeypatch.setattr(mock_telegram, "send_message", original)
    outbox.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.flush()
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 1
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    assert len(mock_telegram.sent) == 1
    assert len(await _rows(db_session, seed_client_group.chat_id)) == 1
    audits = (await db_session.scalars(select(AdminAuditLog).where(
        AdminAuditLog.action == "miniapp_client_reply_delivery",
    ).order_by(AdminAuditLog.id))).all()
    assert [audit.new_state["status"] for audit in audits] == ["pending", "sent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status_code,expected", [
    ("Forbidden: bot was kicked", 403, "failed"),
    ("transport_error:ReadTimeout", None, "uncertain"),
    ("Bad Gateway", 502, "uncertain"),
])
async def test_terminal_and_uncertain_delivery_never_resend_on_repeat(
    db_session, miniapp_on, seed_client_group, mock_telegram, monkeypatch,
    failure, status_code, expected,
):
    row = await _queue_reply(db_session, seed_client_group.chat_id)
    send = AsyncMock(side_effect=TelegramSendError(failure, status_code=status_code))
    monkeypatch.setattr(mock_telegram, "send_message", send)
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    repeated = await _queue_reply(db_session, seed_client_group.chat_id)
    assert repeated.id == row.id
    metadata = (await transcript.transcript_metadata(db_session, [row]))[row.id]
    assert metadata["delivery_status"] == expected and metadata["delivered"] is False
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    # Operator alerts may use send_message too, but the client reply itself runs once.
    assert sum(call.args[0] == seed_client_group.chat_id for call in send.call_args_list) == 1


@pytest.mark.asyncio
async def test_crash_after_send_expires_to_uncertain_without_duplicate(
    db_session, miniapp_on, seed_client_group, mock_telegram,
):
    reply = await _queue_reply(db_session, seed_client_group.chat_id)
    reply_id = reply.id
    chat_id = seed_client_group.chat_id

    async def crash():
        raise RuntimeError("crash after Telegram acknowledgement")

    assert await process_outbox_batch(db_session, telegram=mock_telegram, on_after_send=crash) == 0
    outbox = await _outbox(db_session, chat_id)
    assert outbox.status == "processing"
    outbox.leased_until = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.flush()
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    await db_session.refresh(outbox)
    assert outbox.status == "uncertain"
    repeated = await _queue_reply(db_session, chat_id)
    assert repeated.id == reply_id
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    assert sum(item[0] == chat_id for item in mock_telegram.sent) == 1


@pytest.mark.asyncio
async def test_delivered_price_and_notification_use_same_feed_once(
    db_session, miniapp_on, seed_client_group, mock_telegram,
):
    for kind in ("client_price", "notify"):
        db_session.add(TelegramOutbox(
            dedupe_key=f"existing:{kind}", chat_id=seed_client_group.chat_id,
            kind=kind, text=f"Bot {kind}", status="pending",
        ))
    await db_session.flush()
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 2
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    rows = await _rows(db_session, seed_client_group.chat_id)
    assert [row.text for row in rows] == ["Bot client_price", "Bot notify"]
    for row in rows:
        await transcript.record_delivered_message(
            db_session, chat_id=row.chat_id, tg_message_id=row.tg_message_id,
            text=row.text, dedupe_key=row.dedupe_key,
        )
    assert len(await _rows(db_session, seed_client_group.chat_id)) == 2


@pytest.mark.asyncio
async def test_queued_reply_is_not_sent_after_archive(
    db_session, miniapp_on, seed_client_group, mock_telegram,
):
    row = await _queue_reply(db_session, seed_client_group.chat_id)
    seed_client_group.active = False
    await db_session.flush()
    assert await process_outbox_batch(db_session, telegram=mock_telegram) == 0
    assert mock_telegram.sent == []
    assert (await transcript.transcript_metadata(db_session, [row]))[row.id]["delivery_status"] == "failed"


@pytest.mark.asyncio
async def test_direct_bot_send_edit_and_outbox_hook_do_not_duplicate(
    db_session, miniapp_on, seed_client_group, monkeypatch,
):
    from app.db import session as session_module

    @asynccontextmanager
    async def use_test_session():
        yield db_session

    monkeypatch.setattr(session_module, "get_session_factory", lambda: use_test_session)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 8801}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        telegram = TelegramClient(bot_token="test-token", http_client=http)
        assert await telegram.send_message(seed_client_group.chat_id, "Direct") == 8801
        assert len(await _rows(db_session, seed_client_group.chat_id)) == 1
        await telegram.edit_message_text(seed_client_group.chat_id, 8801, "Edited")
        rows = await _rows(db_session, seed_client_group.chat_id)
        await db_session.refresh(rows[0])
        assert len(rows) == 1 and rows[0].text == "Edited"
        with outbox_delivery_context():
            await telegram.send_message(seed_client_group.chat_id, "Worker persists this")
        await db_session.refresh(rows[0])
        assert rows[0].text == "Edited"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_send_message_timeout_is_not_retried_inside_http_client():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("Lost response", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        telegram = TelegramClient(bot_token="test-token", http_client=http)
        with pytest.raises(TelegramSendError, match="transport_error:ReadTimeout"):
            with outbox_delivery_context():
                await telegram.send_message(-100999, "No duplicate")
    assert calls == 1


@pytest.mark.asyncio
async def test_concurrent_submissions_and_workers_make_one_delivery(engine, miniapp_on, mock_telegram):
    # Real independent test-DB transactions: do not share db_session's connection
    # across tasks (it would hide uniqueness races and is not AsyncSession-safe).
    factory = async_sessionmaker(engine, expire_on_commit=False)
    chat_id = -(2_000_000_000_000 + uuid4().int % 100_000_000_000)
    key = uuid4().hex
    outbox_id = None
    try:
        async with factory() as session:
            session.add(ClientGroup(chat_id=chat_id, title="Concurrent test", active=True))
            await session.commit()

        async def submit():
            async with factory() as session:
                row = await _queue_reply(session, chat_id, key)
                return row.id

        ids = await asyncio.gather(submit(), submit())
        assert ids[0] == ids[1]

        async def deliver(worker):
            async with factory() as session:
                return await process_outbox_batch(session, telegram=mock_telegram, worker_id=worker)

        await asyncio.gather(deliver("transcript-a"), deliver("transcript-b"))
        assert sum(item[0] == chat_id for item in mock_telegram.sent) == 1
        async with factory() as session:
            outbox = await _outbox(session, chat_id)
            outbox_id = outbox.id
            assert outbox.status == "sent"
            assert len(await _rows(session, chat_id)) == 1
            assert await session.scalar(select(func.count()).select_from(AdminAuditLog).where(
                AdminAuditLog.action == "miniapp_client_reply", AdminAuditLog.entity_id == str(chat_id),
            )) == 1
    finally:
        async with factory() as session:
            if outbox_id is None:
                outbox_id = await session.scalar(select(TelegramOutbox.id).where(TelegramOutbox.chat_id == chat_id))
            await session.execute(delete(AdminAuditLog).where(
                AdminAuditLog.action.in_(["miniapp_client_reply", "miniapp_client_reply_delivery"]),
                AdminAuditLog.entity_id.in_([str(chat_id), str(outbox_id)]),
            ))
            await session.execute(delete(ClientGroupMessage).where(ClientGroupMessage.chat_id == chat_id))
            await session.execute(delete(TelegramOutbox).where(TelegramOutbox.chat_id == chat_id))
            await session.execute(delete(ClientGroup).where(ClientGroup.chat_id == chat_id))
            await session.commit()


async def _inbound_rows(
    session: AsyncSession, chat_id: int, count: int, *, start: int
) -> None:
    """Сообщения клиента: уникальные tg_message_id, иначе дедупликация съест строки."""
    for index in range(count):
        await transcript.record_client_group_message(
            session,
            chat_id=chat_id,
            message={"message_id": start + index, "from": {"id": STRANGER_TG_ID}},
            text=f"Клиент {start + index}",
        )


@pytest.mark.asyncio
async def test_unread_marker_is_personal_and_clears_only_for_its_owner(
    miniapp_client, db_session, seed_owner, seed_employee, seed_client_group,
):
    chat_id = seed_client_group.chat_id
    read_path = f"/miniapp/conversations/{chat_id}/read"
    await _inbound_rows(db_session, chat_id, 3, start=900)
    await make_request(session=db_session, employee_id=seed_employee.id)
    await assign_group(db_session, seed_employee.id, seed_client_group.id)

    await login(miniapp_client, OWNER_TG_ID)
    listing = (await miniapp_client.get("/miniapp/conversations")).json()
    assert listing["items"][0]["unread"] == 3 and listing["unread_total"] == 3
    assert (await miniapp_client.get("/miniapp/conversations/unread")).json() == {
        "total": 3, "items": [{"chat_id": chat_id, "unread": 3}],
    }
    reply = await miniapp_client.post(
        f"/miniapp/conversations/{chat_id}/messages",
        json={"text": "Уточняем наличие", "dedupe_key": "unread-outbound"},
    )
    assert reply.status_code == 200
    assert (await miniapp_client.get("/miniapp/conversations")).json()["unread_total"] == 3

    read = await miniapp_client.post(read_path)
    assert read.status_code == 200, read.text
    assert read.json()["last_read_message_id"] == await db_session.scalar(
        select(func.max(ClientGroupMessage.id)).where(ClientGroupMessage.chat_id == chat_id)
    )
    cleared = (await miniapp_client.get("/miniapp/conversations")).json()
    assert cleared["unread_total"] == 0 and cleared["items"][0]["unread"] == 0

    await login(miniapp_client, EMPLOYEE_TG_ID)
    assert (await miniapp_client.get("/miniapp/conversations")).json()["unread_total"] == 3

    await _inbound_rows(db_session, chat_id, 1, start=940)
    assert (await miniapp_client.get("/miniapp/conversations")).json()["items"][0]["unread"] == 4


@pytest.mark.asyncio
async def test_mark_read_is_monotone_and_scoped_to_allowed_chats(
    miniapp_client, db_session, seed_employee, seed_client_group,
):
    other = ClientGroup(chat_id=-1666000000001, title="Не моя группа", active=True)
    db_session.add(other)
    await db_session.flush()
    await _inbound_rows(db_session, other.chat_id, 2, start=920)
    await _inbound_rows(db_session, seed_client_group.chat_id, 2, start=910)
    await make_request(session=db_session, employee_id=seed_employee.id)
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    await login(miniapp_client, EMPLOYEE_TG_ID)

    data = (await miniapp_client.get("/miniapp/conversations/unread")).json()
    assert data["total"] == 2
    assert [item["chat_id"] for item in data["items"]] == [seed_client_group.chat_id]

    denied = await miniapp_client.post(f"/miniapp/conversations/{other.chat_id}/read")
    assert denied.status_code == 403
    assert await db_session.scalar(select(func.count()).select_from(ClientGroupRead)) == 0

    assert (await miniapp_client.post(f"/miniapp/conversations/{seed_client_group.chat_id}/read")).status_code == 200
    # Устаревшая вкладка не должна отматывать маркер назад.
    await db_session.execute(
        sql_text("UPDATE client_group_reads SET last_read_message_id = 100000000 WHERE chat_id = :chat"),
        {"chat": seed_client_group.chat_id},
    )
    stale = await miniapp_client.post(f"/miniapp/conversations/{seed_client_group.chat_id}/read")
    assert stale.status_code == 200 and stale.json()["last_read_message_id"] == 100000000
    assert (await miniapp_client.get("/miniapp/conversations/unread")).json()["total"] == 0


@pytest.mark.asyncio
async def test_unread_total_counts_chats_outside_the_page(
    miniapp_client, db_session, seed_owner, seed_client_group,
):
    extra = [
        ClientGroup(chat_id=-1555000000000 - index, title=f"Группа {index}", active=True)
        for index in range(4)
    ]
    db_session.add_all(extra)
    await db_session.flush()
    await _inbound_rows(db_session, seed_client_group.chat_id, 1, start=960)
    for group in extra:
        await _inbound_rows(db_session, group.chat_id, 1, start=970 + group.id)
    await login(miniapp_client, OWNER_TG_ID)
    page = (await miniapp_client.get("/miniapp/conversations?limit=1")).json()
    assert len(page["items"]) == 1 and page["has_more"] is True
    assert page["unread_total"] == 5


@pytest.mark.asyncio
async def test_messages_route_exposes_suggested_employee_id(
    miniapp_client, db_session, seed_owner, seed_employee, seed_client_group,
):
    path = f"/miniapp/conversations/{seed_client_group.chat_id}/messages"
    await login(miniapp_client, OWNER_TG_ID)
    assert (await miniapp_client.get(path)).json()["chat"]["suggested_employee_id"] is None
    await assign_group(db_session, seed_employee.id, seed_client_group.id)
    assert (await miniapp_client.get(path)).json()["chat"]["suggested_employee_id"] == seed_employee.id
