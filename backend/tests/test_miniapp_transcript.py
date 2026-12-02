"""Транскрипт клиентских бесед: повтор не порождает вторую строку.

Два уровня идемпотентности: ``update_log`` на стороне вебхука и частичный
уникальный индекс ``(chat_id, tg_message_id)`` на стороне самой таблицы. Исходящее
сообщение дедуплицируется по ``dedupe_key`` — второй вызов той же операции не должен
ещё раз написать клиенту.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminAuditLog, ClientGroupMessage, Employee, Owner
from tests.conftest import next_tg_update_id
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    STRANGER_TG_ID,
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
) -> None:
    """Dark launch: выключенный мини-апп не пишет в таблицу вообще."""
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
async def test_command_and_blank_text_are_not_transcribed(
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
    assert await _rows(db_session, seed_group_chat_id) == []


@pytest.mark.asyncio
async def test_outbound_reply_is_idempotent_and_audited(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    mock_telegram,
    seed_owner: Owner,
    seed_group_chat_id: int,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    body = {"text": "По вашей позиции цена 85 000 ₽", "dedupe_key": "req-1:client-reply"}

    first = await miniapp_client.post(
        f"/miniapp/conversations/{seed_group_chat_id}/messages", json=body
    )
    assert first.status_code == 200, first.text
    assert first.json()["message"]["delivered"] is True
    second = await miniapp_client.post(
        f"/miniapp/conversations/{seed_group_chat_id}/messages", json=body
    )
    assert second.status_code == 200, second.text
    assert second.json()["message"]["id"] == first.json()["message"]["id"]

    rows = await _rows(db_session, seed_group_chat_id)
    assert len(rows) == 1
    assert rows[0].direction == "outbound"
    assert rows[0].actor_telegram_id == OWNER_TG_ID
    assert rows[0].tg_message_id is not None
    # Один клиентский ответ = одно сообщение в Telegram, несмотря на два запроса.
    assert len(mock_telegram.sent) == 1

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
    assert len(mock_telegram.sent) == 2


@pytest.mark.asyncio
async def test_employee_sees_only_groups_with_own_requests(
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
    feed = await miniapp_client.get(f"/miniapp/conversations/{seed_group_chat_id}/messages")
    assert feed.status_code == 200, feed.text
    listing = (await miniapp_client.get("/miniapp/conversations")).json()["items"]
    assert [row["chat_id"] for row in listing] == [seed_group_chat_id]
    assert listing[0]["active"] is True
