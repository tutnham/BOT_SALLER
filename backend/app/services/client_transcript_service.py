"""Client-group transcript and transactional Mini App reply enqueueing.

TelegramOutbox owns delivery state; ClientGroupMessage owns the visible message.
No network calls or commits happen between the reply, outbox and audit inserts.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, and_, func, select, update
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    ClientGroup,
    ClientGroupMessage,
    ClientGroupRead,
    Employee,
    Owner,
    SupplierChat,
    TelegramOutbox,
)
from app.db.unit_of_work import commit_or_flush
from app.services.audit_service import record_admin_mutation

logger = logging.getLogger(__name__)

DIRECTION_INBOUND = "inbound"
DIRECTION_OUTBOUND = "outbound"
MINIAPP_REPLY_KIND = "miniapp_client_reply"


class ReplyConflict(ValueError):
    """The same actor/chat/key was already used for a different payload."""


class ConversationUnavailable(ValueError):
    """Missing, private, supplier or archived destination cannot receive replies."""


@dataclass(frozen=True)
class ClientGroupConversation:
    chat_id: int
    title: str
    active: bool
    closed: bool
    message_count: int
    last_text: str | None
    last_sent_at: datetime | None
    last_message: ClientGroupMessage | None = None


def client_group_scope_conditions() -> list[Any]:
    """Граница видимости клиентской беседы в одном месте.

    Приватные, служебные и поставщикные чаты не должны появляться ни в списке
    бесед, ни в счётчике непрочитанного.
    """
    settings = get_settings()
    excluded = [
        value
        for value in (
            settings.admin_alert_chat_id, settings.analytics_chat_id,
            *settings.price_approval_chat_id_list,
        )
        if value is not None
    ]
    return [
        ClientGroup.chat_id < 0,
        ClientGroup.chat_id.not_in(excluded),
        ~select(SupplierChat.id)
        .where(SupplierChat.chat_id == ClientGroup.chat_id)
        .exists(),
    ]


def client_groups_query() -> Select[tuple[ClientGroup]]:
    """Never expose private, supplier or operational chats as client conversations."""
    return select(ClientGroup).where(*client_group_scope_conditions())


async def get_client_group(
    session: AsyncSession, chat_id: int, *, lock: bool = False
) -> ClientGroup | None:
    stmt = (
        client_groups_query().where(ClientGroup.chat_id == chat_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


def _sent_at(message: dict[str, Any]) -> datetime:
    date = message.get("date")
    if isinstance(date, int) and date > 0:
        return datetime.fromtimestamp(date, UTC)
    return datetime.now(UTC)


def message_content(message: dict[str, Any], text: str = "") -> str:
    """Only text/caption or a static placeholder, never file ids, URLs or contacts."""
    content = text or message.get("text") or message.get("caption") or ""
    if content.strip():
        return content[: get_settings().max_message_text_len]
    for field, placeholder in (
        ("photo", "[Фото]"),
        ("video", "[Видео]"),
        ("animation", "[Анимация]"),
        ("document", "[Документ]"),
        ("voice", "[Голосовое сообщение]"),
        ("audio", "[Аудио]"),
        ("video_note", "[Видеосообщение]"),
        ("sticker", "[Стикер]"),
        ("contact", "[Контакт]"),
        ("location", "[Геопозиция]"),
        ("venue", "[Место]"),
        ("poll", "[Опрос]"),
        ("dice", "[Игровое сообщение]"),
    ):
        if message.get(field):
            return placeholder
    return ""


async def record_client_group_message(
    session: AsyncSession,
    *,
    chat_id: int,
    message: dict[str, Any],
    text: str = "",
    edited: bool = False,
) -> None:
    """An optional transcript failure must not abort the webhook transaction."""
    if not get_settings().miniapp_enabled:
        return
    try:
        async with session.begin_nested():
            content = message_content(message, text)
            tg_message_id = int(message.get("message_id") or 0)
            if not content or tg_message_id <= 0:
                return
            group = await get_client_group(session, chat_id)
            if group is None:
                return
            # Живое сообщение клиента возвращает беседу в активные: архив ленты
            # не должен прятать реальную активность. Условный UPDATE, а не чтение
            # с последующей записью: PostgreSQL переоценивает условие после взятия
            # блокировки строки, поэтому закрытие, закоммиченное в этом окне, не
            # теряет возврат беседы.
            await session.execute(
                update(ClientGroup)
                .where(
                    ClientGroup.chat_id == chat_id,
                    ClientGroup.closed_at.is_not(None),
                )
                .values(closed_at=None)
            )
            from_user = message.get("from") or message.get("sender_chat") or {}
            from_id = from_user.get("id")
            stmt = insert(ClientGroupMessage).values(
                chat_id=chat_id,
                client_group_id=group.id,
                tg_message_id=tg_message_id,
                direction=DIRECTION_INBOUND,
                from_telegram_id=int(from_id) if from_id is not None else None,
                text=content,
                sent_at=_sent_at(message),
            )
            conflict = {
                "index_elements": ["chat_id", "tg_message_id"],
                "index_where": sa_text("tg_message_id IS NOT NULL"),
            }
            if edited:
                stmt = stmt.on_conflict_do_update(
                    **conflict,
                    set_={"text": content},
                    where=ClientGroupMessage.direction == DIRECTION_INBOUND,
                )
            else:
                stmt = stmt.on_conflict_do_nothing(**conflict)
            await session.execute(stmt)
    except Exception:  # noqa: BLE001 - isolate the optional webhook side effect
        logger.warning(
            "client transcript inbound failed chat_id=%s", chat_id, exc_info=True
        )


def reply_dedupe_key(actor_telegram_id: int, chat_id: int, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"{MINIAPP_REPLY_KIND}:{actor_telegram_id}:{chat_id}:{digest}"


async def record_outbound_reply(
    session: AsyncSession,
    *,
    chat_id: int,
    text: str,
    actor_telegram_id: int,
    dedupe_key: str,
) -> ClientGroupMessage:
    """Atomically enqueue a reply, its transcript and audit. Never send inline.

    Reusing a key is a status lookup, not a replay. Definitive transient failures
    are retried by the worker; dead/uncertain deliveries require operator action.
    PostgreSQL's unique outbox key serializes concurrent identical submissions.
    """
    if not get_settings().miniapp_enabled:
        raise ConversationUnavailable("miniapp_disabled")
    key = reply_dedupe_key(actor_telegram_id, chat_id, dedupe_key)
    async with session.begin_nested():
        group = await session.scalar(
            client_groups_query()
            .where(ClientGroup.chat_id == chat_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if group is None or not group.active:
            raise ConversationUnavailable("client_group_inactive_or_missing")
        inserted_id = (
            await session.execute(
                insert(TelegramOutbox)
                .values(
                    dedupe_key=key,
                    chat_id=chat_id,
                    text=text,
                    kind=MINIAPP_REPLY_KIND,
                    status="pending",
                )
                .on_conflict_do_nothing(index_elements=["dedupe_key"])
                .returning(TelegramOutbox.id)
            )
        ).scalar_one_or_none()
        if inserted_id is None:
            existing = await session.scalar(
                select(TelegramOutbox).where(TelegramOutbox.dedupe_key == key)
            )
            if existing is None or existing.text != text or existing.chat_id != chat_id:
                raise ReplyConflict("dedupe_key_payload_conflict")
            row = await session.scalar(
                select(ClientGroupMessage).where(ClientGroupMessage.dedupe_key == key)
            )
            if row is None:
                raise RuntimeError("client_reply_outbox_without_transcript")
        else:
            row = ClientGroupMessage(
                chat_id=chat_id,
                client_group_id=group.id,
                direction=DIRECTION_OUTBOUND,
                actor_telegram_id=actor_telegram_id,
                dedupe_key=key,
                text=text,
                sent_at=datetime.now(UTC),
            )
            session.add(row)
            await session.flush()
            await record_admin_mutation(
                session,
                action=MINIAPP_REPLY_KIND,
                entity_type="client_group",
                entity_id=str(chat_id),
                actor_telegram_id=actor_telegram_id,
                new_state={
                    "dedupe_key": key,
                    "outbox_id": inserted_id,
                    "message_id": row.id,
                    "delivery_status": "pending",
                },
                outcome="queued",
            )
    await commit_or_flush(session)
    return row


async def record_delivered_message(
    session: AsyncSession,
    *,
    chat_id: int,
    tg_message_id: int,
    text: str,
    dedupe_key: str | None = None,
    sent_at: datetime | None = None,
) -> None:
    """Use the caller's transaction; outbox state and transcript commit together."""
    if not get_settings().miniapp_enabled or tg_message_id <= 0:
        return
    group = await get_client_group(session, chat_id)
    if group is None:
        return
    if dedupe_key is not None:
        pending = await session.scalar(
            select(ClientGroupMessage)
            .where(ClientGroupMessage.dedupe_key == dedupe_key)
            .with_for_update()
        )
        if pending is not None:
            if pending.chat_id != chat_id or pending.text != text:
                raise ReplyConflict("outbound_transcript_payload_conflict")
            pending.tg_message_id = tg_message_id
            pending.sent_at = sent_at or datetime.now(UTC)
            await session.flush()
            return
    await session.execute(
        insert(ClientGroupMessage)
        .values(
            chat_id=chat_id,
            client_group_id=group.id,
            tg_message_id=tg_message_id,
            direction=DIRECTION_OUTBOUND,
            dedupe_key=dedupe_key,
            text=text,
            sent_at=sent_at or datetime.now(UTC),
        )
        .on_conflict_do_update(
            index_elements=["chat_id", "tg_message_id"],
            index_where=sa_text("tg_message_id IS NOT NULL"),
            set_={"text": text},
            where=ClientGroupMessage.direction == DIRECTION_OUTBOUND,
        )
    )


async def record_reply_delivery_audit(
    session: AsyncSession, outbox: TelegramOutbox
) -> None:
    if outbox.kind != MINIAPP_REPLY_KIND:
        return
    reply = await session.scalar(
        select(ClientGroupMessage).where(
            ClientGroupMessage.dedupe_key == outbox.dedupe_key
        )
    )
    await record_admin_mutation(
        session,
        action="miniapp_client_reply_delivery",
        entity_type="telegram_outbox",
        entity_id=str(outbox.id),
        actor_telegram_id=reply.actor_telegram_id if reply else None,
        new_state={"status": outbox.status, "tg_message_id": outbox.tg_message_id},
        outcome=outbox.status,
    )


async def record_direct_delivery(
    *, chat_id: int, tg_message_id: int, text: str
) -> None:
    """Best-effort hook after a *successful* direct Bot API send/edit.

    A separate session keeps a later handler rollback from deleting delivered
    messages. Outbox sends suppress this hook and persist in their own transaction.
    """
    if not get_settings().miniapp_enabled or chat_id >= 0:
        return
    try:
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            await record_delivered_message(
                session,
                chat_id=chat_id,
                tg_message_id=tg_message_id,
                text=text,
            )
            await session.commit()
    except Exception:  # noqa: BLE001 - never retry an already delivered send
        logger.warning(
            "client transcript outbound failed chat_id=%s", chat_id, exc_info=True
        )


async def transcript_metadata(
    session: AsyncSession,
    rows: list[ClientGroupMessage],
) -> dict[int, dict[str, Any]]:
    """Bulk enrichment without changing the model or shared serializer."""
    keys = [row.dedupe_key for row in rows if row.dedupe_key]
    deliveries = (
        {
            row.dedupe_key: row
            for row in (
                await session.scalars(
                    select(TelegramOutbox).where(TelegramOutbox.dedupe_key.in_(keys))
                )
            ).all()
        }
        if keys
        else {}
    )
    ids = {
        value
        for row in rows
        for value in (row.actor_telegram_id, row.from_telegram_id)
        if value is not None
    }
    names: dict[int, str] = {}
    if ids:
        for model in (Employee, Owner):
            for tg_id, name in (
                await session.execute(
                    select(model.telegram_id, model.name).where(
                        model.telegram_id.in_(ids)
                    )
                )
            ).all():
                if name:
                    names[int(tg_id)] = name
    result = {}
    for row in rows:
        outbox = deliveries.get(row.dedupe_key)
        if outbox is not None:
            status = {"processing": "pending", "dead": "failed"}.get(
                outbox.status, outbox.status
            )
            # A lost acknowledgement must not be presented as a safe retry.
            if (
                outbox.status == "processing"
                and outbox.leased_until is not None
                and outbox.leased_until <= datetime.now(UTC)
            ):
                status = "uncertain"
        else:
            status = "sent" if row.tg_message_id is not None else "uncertain"
        sender_id = row.from_telegram_id or row.actor_telegram_id
        actor_name = names.get(row.actor_telegram_id) if row.actor_telegram_id else None
        author_name = actor_name or names.get(row.from_telegram_id)
        if not author_name:
            author_name = "Бот" if row.direction == DIRECTION_OUTBOUND else "Клиент"
        result[row.id] = {
            "actor_name": actor_name,
            "author_name": author_name,
            "sender_telegram_id": sender_id,
            "delivery_status": status,
            "delivered": status == "sent",
        }
    return result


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
    # One extra row is permitted for the route's has_more calculation.
    stmt = stmt.order_by(ClientGroupMessage.id.desc()).limit(max(1, min(limit, 201)))
    rows = list((await session.execute(stmt)).scalars().all())
    rows.reverse()
    return rows


async def list_conversations(
    session: AsyncSession,
    *,
    limit: int = 50,
    offset: int = 0,
    allowed_chat_ids: set[int] | None = None,
    closed: bool | None = None,
) -> list[ClientGroupConversation]:
    """``closed`` фильтрует ленту по завершённости; ``None`` — и те и другие.

    Завершённость — ``closed_at`` (признак ленты мини-аппа), а не ``active``
    (kill-switch владельца для бота). По умолчанию ``None``: счётчики и старые
    вызовы обязаны видеть все беседы, иначе фильтр случайно спрячет строки там,
    где его не просили.
    """
    stmt = client_groups_query()
    if allowed_chat_ids is not None:
        stmt = stmt.where(ClientGroup.chat_id.in_(allowed_chat_ids))
    if closed is not None:
        stmt = stmt.where(
            ClientGroup.closed_at.is_not(None)
            if closed
            else ClientGroup.closed_at.is_(None)
        )
    groups = list(
        (
            await session.scalars(
                stmt.order_by(
                    ClientGroup.closed_at.is_(None).desc(), ClientGroup.id.desc()
                )
                .offset(max(0, offset))
                .limit(max(1, min(limit, 201)))
            )
        ).all()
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
    last_rows = (
        {
            int(row.id): row
            for row in (
                await session.scalars(
                    select(ClientGroupMessage).where(
                        ClientGroupMessage.id.in_(last_ids)
                    )
                )
            ).all()
        }
        if last_ids
        else {}
    )
    conversations = []
    for group in groups:
        stat = stats.get(int(group.chat_id))
        last = (
            last_rows.get(int(stat.last_id))
            if stat is not None and stat.last_id
            else None
        )
        conversations.append(
            ClientGroupConversation(
                chat_id=int(group.chat_id),
                title=group.title or "",
                active=bool(group.active),
                closed=group.closed_at is not None,
                message_count=int(stat.message_count) if stat is not None else 0,
                last_text=last.text if last is not None else None,
                last_sent_at=last.sent_at if last is not None else None,
                last_message=last,
            )
        )
    return conversations


async def unread_by_chat(
    session: AsyncSession,
    *,
    actor_telegram_id: int,
    allowed_chat_ids: set[int] | None = None,
) -> tuple[dict[int, int], int]:
    """Личные непрочитанные: входящие с id больше метки этого актора.

    Отдельный запрос, а не расширение ``list_conversations``: тот считает сводку
    страницы, и его порядок с пагинацией покрыты тестами. Итог (второй элемент)
    не считает завершённые беседы — бейдж вкладки показывает активную работу;
    per-chat счётчик завершённой остаётся для строки под чипом «Завершённые».
    """
    marker = func.coalesce(ClientGroupRead.last_read_message_id, 0)
    stmt = (
        select(
            ClientGroupMessage.chat_id,
            ClientGroup.closed_at,
            func.count()
            .filter(
                ClientGroupMessage.direction == DIRECTION_INBOUND,
                ClientGroupMessage.id > marker,
            )
            .label("unread"),
        )
        .select_from(ClientGroup)
        .join(ClientGroupMessage, ClientGroupMessage.chat_id == ClientGroup.chat_id)
        .outerjoin(
            ClientGroupRead,
            and_(
                ClientGroupRead.chat_id == ClientGroup.chat_id,
                ClientGroupRead.actor_telegram_id == actor_telegram_id,
            ),
        )
        .where(*client_group_scope_conditions())
        .group_by(ClientGroupMessage.chat_id, ClientGroup.closed_at)
    )
    if allowed_chat_ids is not None:
        stmt = stmt.where(ClientGroupMessage.chat_id.in_(allowed_chat_ids))
    rows = (await session.execute(stmt)).all()
    counts = {
        int(row.chat_id): int(row.unread)
        for row in rows
        if int(row.unread) > 0
    }
    total = sum(
        int(row.unread)
        for row in rows
        if row.closed_at is None and int(row.unread) > 0
    )
    return counts, total


async def mark_chat_read(
    session: AsyncSession,
    *,
    chat_id: int,
    actor_telegram_id: int,
) -> int:
    """Поднимает метку прочтения до последнего сообщения беседы.

    Один оператор: PK ``(actor, chat)`` разбирает гонку между вкладками, а
    ``GREATEST`` не даёт устаревшей вкладке отмотать прочитанное назад.
    """
    last_id = int(
        await session.scalar(
            select(func.max(ClientGroupMessage.id)).where(
                ClientGroupMessage.chat_id == chat_id
            )
        )
        or 0
    )
    stmt = insert(ClientGroupRead).values(
        actor_telegram_id=actor_telegram_id,
        chat_id=chat_id,
        last_read_message_id=last_id,
    )
    stored = await session.scalar(
        stmt.on_conflict_do_update(
            index_elements=["actor_telegram_id", "chat_id"],
            set_={
                "last_read_message_id": func.greatest(
                    ClientGroupRead.last_read_message_id,
                    stmt.excluded.last_read_message_id,
                ),
                "updated_at": func.now(),
            },
        ).returning(ClientGroupRead.last_read_message_id)
    )
    # Возвращаем сохранённый маркер, а не max(id) беседы: устаревшая вкладка обязана
    # увидеть, что прочитанное не отмоталось назад.
    return int(stored if stored is not None else last_id)
