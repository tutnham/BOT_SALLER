"""Завершение беседы: отдельный признак ``closed_at``, kill-switch владельца не задет.

Клиентская группа остаётся активной для бота: чтение и отправка в завершённой
беседе работают, лента и счётчики мини-аппа фильтруются по ``closed_at``,
входящее сообщение клиента возвращает беседу в активные. Эксперимент, не
основной продукт: файл удаляется вместе с остальными ``tests/test_miniapp_*.py``
(реестр — ``docs/MINIAPP_EXPERIMENT.md``).
"""

from __future__ import annotations

# Imported pytest fixtures are intentionally reused as test parameter names.
# ruff: noqa: F811
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminAuditLog, ClientGroup, ClientGroupMessage
from app.services import client_transcript_service as transcript
from tests.conftest import MockTelegramClient
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    assign_group,
    login,
    miniapp_client,  # noqa: F401
)


def _chat_ids(payload: dict) -> list[int]:
    return [int(row["chat_id"]) for row in payload["items"]]


async def _row(
    miniapp_client: AsyncClient, chat_id: int, state: str | None = None
) -> dict | None:
    query = f"?state={state}" if state else ""
    rows = (await miniapp_client.get("/miniapp/conversations" + query)).json()["items"]
    return next((row for row in rows if int(row["chat_id"]) == chat_id), None)


async def test_owner_closes_and_reopens_a_chat(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
    mock_telegram: MockTelegramClient,  # noqa: F811
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    chat_id = int(seed_client_group.chat_id)
    path = f"/miniapp/conversations/{chat_id}"

    closed = await miniapp_client.patch(path, json={"closed": True})

    assert closed.status_code == 200, closed.text
    assert closed.json() == {"chat_id": chat_id, "closed": True}
    # Kill-switch владельца закрытием не задевается: бот обслуживает группу дальше.
    assert seed_client_group.active is True
    assert seed_client_group.closed_at is not None
    assert mock_telegram.sent == []
    assert await _row(miniapp_client, chat_id, "active") is None
    closed_row = await _row(miniapp_client, chat_id, "closed")
    assert closed_row is not None and closed_row["closed"] is True
    assert await _row(miniapp_client, chat_id) is not None

    reopened = await miniapp_client.patch(path, json={"closed": False})

    assert reopened.json() == {"chat_id": chat_id, "closed": False}
    assert seed_client_group.closed_at is None
    reopened_row = await _row(miniapp_client, chat_id, "active")
    assert reopened_row is not None and reopened_row["closed"] is False


async def test_close_is_idempotent_and_audited(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    chat_id = int(seed_client_group.chat_id)
    path = f"/miniapp/conversations/{chat_id}"

    for _ in range(2):
        assert (await miniapp_client.patch(path, json={"closed": True})).status_code == 200
    assert (await miniapp_client.patch(path, json={"closed": False})).status_code == 200

    audits = (
        await db_session.scalars(
            select(AdminAuditLog)
            .where(
                AdminAuditLog.action == "miniapp_chat_state",
                AdminAuditLog.entity_type == "client_group",
                AdminAuditLog.entity_id == str(chat_id),
            )
            .order_by(AdminAuditLog.id)
        )
    ).all()
    # Повтор с тем же значением не пишет вторую строку аудита.
    assert [audit.previous_state["closed"] for audit in audits] == [False, True]
    assert [audit.new_state["closed"] for audit in audits] == [True, False]


async def test_closed_chat_still_reads_and_sends(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
    mock_telegram: MockTelegramClient,  # noqa: F811
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    chat_id = int(seed_client_group.chat_id)
    assert (
        await miniapp_client.patch(f"/miniapp/conversations/{chat_id}", json={"closed": True})
    ).status_code == 200

    feed = await miniapp_client.get(f"/miniapp/conversations/{chat_id}/messages")
    reply = await miniapp_client.post(
        f"/miniapp/conversations/{chat_id}/messages",
        json={"text": "Цена готова", "dedupe_key": "close-test-1"},
    )

    assert feed.status_code == 200, feed.text
    assert feed.json()["chat"]["closed"] is True
    assert feed.json()["chat"]["active"] is True
    # Завершённая беседа — архив ленты, а не выключатель доставки: ответ встаёт в очередь.
    assert reply.status_code == 200, reply.text
    assert mock_telegram.sent == []


async def test_employee_closes_only_assigned_chats(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
    seed_employee,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
) -> None:
    await login(miniapp_client, EMPLOYEE_TG_ID)
    path = f"/miniapp/conversations/{seed_client_group.chat_id}"

    denied = await miniapp_client.patch(path, json={"closed": True})

    assert denied.status_code == 403, denied.text
    assert seed_client_group.closed_at is None

    await assign_group(db_session, int(seed_employee.id), int(seed_client_group.id))
    allowed = await miniapp_client.patch(path, json={"closed": True})

    assert allowed.status_code == 200, allowed.text
    assert seed_client_group.closed_at is not None


@pytest.mark.parametrize("body", [{"closed": "да"}, {}])
async def test_chat_state_requires_a_boolean(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
    body: dict,
) -> None:
    await login(miniapp_client, OWNER_TG_ID)

    response = await miniapp_client.patch(
        f"/miniapp/conversations/{seed_client_group.chat_id}", json=body
    )

    assert response.status_code == 422, response.text
    assert seed_client_group.closed_at is None


async def test_state_filter_and_target_are_checked(
    miniapp_client: AsyncClient,  # noqa: F811
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
) -> None:
    await login(miniapp_client, OWNER_TG_ID)

    bogus = await miniapp_client.get("/miniapp/conversations?state=bogus")
    missing = await miniapp_client.patch(
        "/miniapp/conversations/-100999000123", json={"closed": True}
    )

    assert bogus.status_code == 422, bogus.text
    assert missing.status_code == 404, missing.text


async def test_inbound_client_message_reopens_a_closed_chat(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    chat_id = int(seed_client_group.chat_id)
    assert (
        await miniapp_client.patch(f"/miniapp/conversations/{chat_id}", json={"closed": True})
    ).status_code == 200

    await transcript.record_client_group_message(
        db_session,
        chat_id=chat_id,
        message={"message_id": 910, "from": {"id": 501}},
        text="А сколько стоит?",
    )

    await db_session.refresh(seed_client_group)
    assert seed_client_group.closed_at is None
    rows = (
        await db_session.scalars(
            select(ClientGroupMessage).where(ClientGroupMessage.chat_id == chat_id)
        )
    ).all()
    assert [row.text for row in rows] == ["А сколько стоит?"]


async def test_unread_total_ignores_closed_chats(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
    seed_client_group: ClientGroup,  # noqa: F811, PT001
) -> None:
    other = ClientGroup(chat_id=-1999000000001, title="Другая", active=True)
    db_session.add(other)
    await db_session.flush()
    for index, group in enumerate((seed_client_group, other)):
        await transcript.record_client_group_message(
            db_session,
            chat_id=int(group.chat_id),
            message={"message_id": 930 + index, "from": {"id": 502}},
            text=f"Вопрос {index}",
        )
    await login(miniapp_client, OWNER_TG_ID)
    assert (await miniapp_client.get("/miniapp/conversations?state=active")).json()[
        "unread_total"
    ] == 2

    assert (
        await miniapp_client.patch(f"/miniapp/conversations/{int(other.chat_id)}", json={"closed": True})
    ).status_code == 200

    active = (await miniapp_client.get("/miniapp/conversations?state=active")).json()
    closed = (await miniapp_client.get("/miniapp/conversations?state=closed")).json()
    unread = (await miniapp_client.get("/miniapp/conversations/unread")).json()
    # Бейдж вкладки считает только активные беседы; per-chat счётчик завершённой остаётся.
    assert active["unread_total"] == 1
    assert unread["total"] == 1
    assert _chat_ids(closed) == [int(other.chat_id)]
    assert closed["items"][0]["unread"] == 1


async def test_stats_chats_open_ignores_closed(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
) -> None:
    await login(miniapp_client, OWNER_TG_ID)
    base = (await miniapp_client.get("/miniapp/stats")).json()
    group = ClientGroup(chat_id=-1999000000002, title="Ещё одна", active=True)
    db_session.add(group)
    await db_session.flush()
    assert (await miniapp_client.get("/miniapp/stats")).json()["chats_open"] - base[
        "chats_open"
    ] == 1

    assert (
        await miniapp_client.patch(f"/miniapp/conversations/{int(group.chat_id)}", json={"closed": True})
    ).status_code == 200

    assert (await miniapp_client.get("/miniapp/stats")).json()["chats_open"] - base[
        "chats_open"
    ] == 0


async def test_stats_chats_open_matches_the_active_feed_for_disabled_group(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_owner,  # noqa: PT001
) -> None:
    """Выключенная владельцем группа остаётся открытой беседой: плитка и лента сходятся.

    ``active`` — kill-switch бота, а не признак завершённости, поэтому плитка
    считает только ``closed_at``. Если фильтр разъедётся, владелец увидит число,
    не совпадающее со строками вкладки.
    """
    await login(miniapp_client, OWNER_TG_ID)
    base = (await miniapp_client.get("/miniapp/stats")).json()["chats_open"]
    group = ClientGroup(chat_id=-1999000000003, title="Выключенная", active=False)
    db_session.add(group)
    await db_session.flush()

    chats_open = (await miniapp_client.get("/miniapp/stats")).json()["chats_open"]
    feed = (await miniapp_client.get("/miniapp/conversations?state=active")).json()

    assert chats_open - base == 1
    assert int(group.chat_id) in _chat_ids(feed)
