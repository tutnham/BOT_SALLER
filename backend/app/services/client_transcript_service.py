"""Транскрипт клиентских бесед: то, что вебхук иначе выбрасывает как "ignored".

Используется двумя путями: горячим вебхуком (входящие сообщения) и мини-аппом
(список бесед, лента, ответ сотрудника от имени бота). Бизнес-решений здесь нет —
только хранение текста, который Telegram уже доставил.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ClientGroup, ClientGroupMessage
from app.db.unit_of_work import commit_or_flush
from app.services.audit_service import record_admin_mutation
from app.telegram.client import TelegramClientProtocol

logger = logging.getLogger(__name__)

DIRECTION_INBOUND = "inbound"
DIRECTION_OUTBOUND = "outbound"


@dataclass(frozen=True)
class ClientGroupConversation:
    chat_id: int
    title: str
    active: bool
    message_count: int
    last_text: str | None
    last_sent_at: datetime | None


def _sent_at(message: dict[str, Any]) -> datetime:
    date = message.get("date")
    if isinstance(date, int) and date > 0:
        return datetime.fromtimestamp(date, UTC)
    return datetime.now(UTC)


async def _client_group_id(session: AsyncSession, chat_id: int) -> int | None:
    group_id = await session.scalar(select(ClientGroup.id).where(ClientGroup.chat_id == chat_id))
    return int(group_id) if group_id is not None else None


async def record_client_group_message(
    session: AsyncSession,
    *,
    chat_id: int,
    message: dict[str, Any],
    text: str,
) -> None:
    """Сохранить входящее сообщение клиентской группы. Никогда не бросает.

    Молчание здесь предпочтительнее ошибки: этот вызов стоит в горячем пути
    вебхука, и падение транскрипта не должно превращаться в 500 и повторную
    доставку всего апдейта.
    """
    try:
        if not text.strip():
            return
        tg_message_id = int(message.get("message_id") or 0)
        from_user = message.get("from") or {}
        from_id = from_user.get("id")
        stmt = (
            insert(ClientGroupMessage)
            .values(
                chat_id=chat_id,
                client_group_id=await _client_group_id(session, chat_id),
                tg_message_id=tg_message_id or None,
                direction=DIRECTION_INBOUND,
                from_telegram_id=int(from_id) if from_id is not None else None,
                actor_telegram_id=None,
                dedupe_key=None,
                text=text,
                sent_at=_sent_at(message),
            )
            .on_conflict_do_nothing(
                index_elements=["chat_id", "tg_message_id"],
                index_where=sa_text("tg_message_id IS NOT NULL"),
            )
        )
        await session.execute(stmt)
    except Exception:  # noqa: BLE001 - транскрипт не должен ломать обработку апдейта
        logger.warning("client transcript inbound failed chat_id=%s", chat_id, exc_info=True)


async def record_outbound_reply(
    session: AsyncSession,
    *,
    chat_id: int,
    text: str,
    actor_telegram_id: int,
    dedupe_key: str,
    telegram: TelegramClientProtocol,
) -> ClientGroupMessage:
    """Отправить текст ботом в клиентскую группу и записать его в ленту.

    Строка появляется до отправки и фиксируется по ``dedupe_key``: повтор того же
    действия не порождает второго сообщения.
    """
    stmt = (
        insert(ClientGroupMessage)
        .values(
            chat_id=chat_id,
            client_group_id=await _client_group_id(session, chat_id),
            tg_message_id=None,
            direction=DIRECTION_OUTBOUND,
            from_telegram_id=None,
            actor_telegram_id=actor_telegram_id,
            dedupe_key=dedupe_key,
            text=text,
            sent_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(
            index_elements=["dedupe_key"],
            index_where=sa_text("dedupe_key IS NOT NULL"),
        )
        .returning(ClientGroupMessage.id)
    )
    inserted_id = (await session.execute(stmt)).scalar_one_or_none()
    if inserted_id is None:
        existing = await session.scalar(
            select(ClientGroupMessage).where(ClientGroupMessage.dedupe_key == dedupe_key)
        )
        if existing is not None:
            return existing
    await commit_or_flush(session)
    row = await session.get(ClientGroupMessage, inserted_id)
    if row is None:  # pragma: no cover - строка только что вставлена
        raise RuntimeError("client transcript row disappeared")
    try:
        tg_message_id = await telegram.send_message(chat_id, text)
    except Exception as exc:
        await commit_or_flush(session)
        await record_admin_mutation(
            session,
            action="miniapp_client_reply",
            entity_type="client_group",
            entity_id=str(chat_id),
            actor_telegram_id=actor_telegram_id,
            new_state={"dedupe_key": dedupe_key, "error_type": type(exc).__name__},
            outcome="failed",
        )
        raise
    row.tg_message_id = int(tg_message_id)
    await commit_or_flush(session)
    await record_admin_mutation(
        session,
        action="miniapp_client_reply",
        entity_type="client_group",
        entity_id=str(chat_id),
        actor_telegram_id=actor_telegram_id,
        new_state={"dedupe_key": dedupe_key, "tg_message_id": int(tg_message_id)},
    )
    return row


async def load_transcript(
    session: AsyncSession,
    *,
    chat_id: int,
    before_id: int | None = None,
    limit: int = 50,
) -> list[ClientGroupMessage]:
    stmt = select(ClientGroupMessage).where(ClientGroupMessage.chat_id == chat_id)
    if before_id is not None:
        stmt = stmt.where(ClientGroupMessage.id < before_id)
    stmt = stmt.order_by(ClientGroupMessage.id.desc()).limit(max(1, min(limit, 200)))
    rows = list((await session.execute(stmt)).scalars().all())
    rows.reverse()
    return rows


async def list_conversations(
    session: AsyncSession,
    *,
    limit: int = 50,
) -> list[ClientGroupConversation]:
    groups = list(
        (
            await session.execute(
                select(ClientGroup).order_by(ClientGroup.active.desc(), ClientGroup.id.desc()).limit(
                    max(1, min(limit, 200))
                )
            )
        )
        .scalars()
        .all()
    )
    if not groups:
        return []
    chat_ids = [int(group.chat_id) for group in groups]
    stats = {
        int(row.chat_id): row
        for row in (
            await session.execute(
                select(
                    ClientGroupMessage.chat_id,
                    func.count().label("message_count"),
                    func.max(ClientGroupMessage.id).label("last_id"),
                )
                .where(ClientGroupMessage.chat_id.in_(chat_ids))
                .group_by(ClientGroupMessage.chat_id)
            )
        ).all()
    }
    last_ids = [int(row.last_id) for row in stats.values() if row.last_id]
    last_rows: dict[int, ClientGroupMessage] = {}
    if last_ids:
        last_rows = {
            int(row.id): row
            for row in (
                await session.execute(
                    select(ClientGroupMessage).where(ClientGroupMessage.id.in_(last_ids))
                )
            )
            .scalars()
            .all()
        }
    conversations: list[ClientGroupConversation] = []
    for group in groups:
        stat = stats.get(int(group.chat_id))
        last = last_rows.get(int(stat.last_id)) if stat is not None and stat.last_id else None
        conversations.append(
            ClientGroupConversation(
                chat_id=int(group.chat_id),
                title=group.title or "",
                active=bool(group.active),
                message_count=int(stat.message_count) if stat is not None else 0,
                last_text=last.text if last is not None else None,
                last_sent_at=last.sent_at if last is not None else None,
            )
        )
    return conversations
