"""Клиентские беседы: лента и ответы через transactional Telegram outbox."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import ClientGroup, MiniAppSubmission
from app.db.unit_of_work import commit_or_flush
from app.handlers.batch_callbacks import send_batch_preview
from app.handlers.employee_commands import handle_employee_message
from app.miniapp import labels
from app.miniapp.deps import SessionDep, Staff, TelegramDep
from app.miniapp.errors import service_errors
from app.miniapp.principal import log_action
from app.miniapp.readmodel import employee_group_chat_ids, suggested_employee_id
from app.miniapp.routes.requests import _atomic
from app.miniapp.schemas import AskIn, ChatStateIn, ReplyIn
from app.miniapp.serialize import stamp, transcript_row
from app.services.audit_service import record_admin_mutation
from app.services.batch_request_service import create_draft_batch, should_use_batch_flow
from app.services.client_transcript_service import (
    ConversationUnavailable,
    ReplyConflict,
    get_client_group,
    list_conversations,
    load_transcript,
    mark_chat_read,
    record_outbound_reply,
    transcript_metadata,
    unread_by_chat,
)
from app.services.request_service import create_request
from app.telegram.client import push_telegram_client, reset_telegram_client
from app.telegram.staff_send import StaffFeedbackCapture

router = APIRouter()


async def _allowed_chats(principal: Staff, session: Any) -> set[int] | None:
    if principal.role == "owner":
        return None
    if principal.employee_id is None:
        return set()
    return await employee_group_chat_ids(session, int(principal.employee_id))


async def _require_chat(
    principal: Staff,
    session: Any,
    chat_id: int,
    *,
    sending: bool = False,
    lock: bool = False,
) -> ClientGroup:
    allowed = await _allowed_chats(principal, session)
    if allowed is not None and chat_id not in allowed:
        # Сотрудник авторизован, но эта беседа не назначена ему: generic «не сотрудник»
        # сбивает с толку, поэтому подсказываем, кто и где выдаёт доступ.
        raise HTTPException(
            status_code=403,
            detail=(
                "Эта клиентская беседа не назначена вашему сотруднику. "
                "Доступ выдаёт владелец в разделе «Сотрудники»."
            ),
        )
    group = await get_client_group(session, chat_id, lock=lock)
    if group is None:
        raise HTTPException(status_code=404, detail="Клиентская беседа не найдена.")
    if sending and not group.active:
        raise HTTPException(
            status_code=409, detail="Беседа архивная. Отправка запрещена."
        )
    return group


async def _ask_employee_id(
    session: Any, principal: Staff, chat_id: int
) -> int:
    if principal.role == "employee":
        if principal.employee_id is None:
            raise HTTPException(status_code=403, detail=labels.UI_TEXTS["staff_action_required"])
        return int(principal.employee_id)
    employee_id = await suggested_employee_id(session, int(chat_id))
    if employee_id is None:
        raise HTTPException(
            status_code=409, detail=labels.UI_TEXTS["ask_employee_required"]
        )
    return int(employee_id)


async def _dispatch_group_ask(
    session: Any,
    *,
    chat_id: int,
    employee_id: int,
    principal: Staff,
    source_text: str,
    telegram: Any,
) -> str:
    capture = StaffFeedbackCapture(
        telegram,
        group_chat_id=int(chat_id),
        receiver_user_id=int(principal.tg_id),
    )
    token = push_telegram_client(capture)
    try:
        if principal.role == "employee":
            message = {
                "chat": {"id": int(chat_id), "type": "supergroup"},
                "from": {"id": int(principal.tg_id)},
                "text": f"/ask {source_text}",
            }
            await handle_employee_message(session, message, telegram=capture)
        elif should_use_batch_flow(source_text):
            batch = await create_draft_batch(
                session,
                group_chat_id=int(chat_id),
                employee_id=employee_id,
                source_text=source_text,
            )
            await commit_or_flush(session)
            await send_batch_preview(
                session,
                batch_id=batch.id,
                chat_id=int(chat_id),
                telegram=capture,
            )
        else:
            await create_request(
                session,
                group_chat_id=int(chat_id),
                employee_id=employee_id,
                source_text=source_text,
                telegram=capture,
                reply_chat_id=int(chat_id),
            )
    finally:
        reset_telegram_client(token)
    return capture.last_staff_text or labels.UI_TEXTS["ask_ok"]


@router.post("/conversations/{chat_id}/ask")
async def conversation_ask(
    chat_id: int,
    payload: AskIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    await _require_chat(principal, session, chat_id, sending=True)
    try:
        text_length = len(payload.text.encode("utf-16-le")) // 2
        payload.dedupe_key.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(
            status_code=422, detail="Некорректная кодировка текста или ключа."
        ) from exc
    if (
        text_length > 4000
        or len(payload.dedupe_key) > 128
        or "\x00" in payload.text
        or "\x00" in payload.dedupe_key
    ):
        raise HTTPException(
            status_code=422,
            detail="Непустой текст до 4000 символов и ключ до 128 символов обязательны.",
        )
    source_text = payload.text.strip()
    async with _atomic(session):
        submission = None
        digest = hashlib.sha256(
            json.dumps(
                {"chat_id": int(chat_id), "text": source_text},
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        inserted = await session.scalar(
            insert(MiniAppSubmission)
            .values(
                actor_telegram_id=principal.tg_id,
                idempotency_key=payload.dedupe_key,
                payload_hash=digest,
            )
            .on_conflict_do_nothing(constraint="uq_miniapp_submission_actor_key")
            .returning(MiniAppSubmission.id)
        )
        submission = await session.scalar(
            select(MiniAppSubmission)
            .where(
                MiniAppSubmission.actor_telegram_id == principal.tg_id,
                MiniAppSubmission.idempotency_key == payload.dedupe_key,
            )
            .with_for_update()
        )
        if submission is None:
            raise RuntimeError("miniapp_submission_missing")
        if submission.payload_hash != digest:
            raise HTTPException(
                status_code=409, detail="Этот ключ уже использован для другого текста."
            )
        if inserted is None:
            if submission.response_json is None:
                raise HTTPException(
                    status_code=409, detail="Создание заявки ещё не завершено"
                )
            return submission.response_json
        employee_id = await _ask_employee_id(session, principal, chat_id)
        with service_errors():
            bot_text = await _dispatch_group_ask(
                session,
                chat_id=chat_id,
                employee_id=employee_id,
                principal=principal,
                source_text=source_text,
                telegram=telegram,
            )
        result = {"bot_text": bot_text}
        submission.response_json = result
        log_action(principal, f"conversation_ask chat_id={chat_id}")
        return result


@router.get("/conversations")
async def conversations(
    principal: Staff,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    state: str = Query(default="all", pattern="^(active|closed|all)$"),
) -> dict[str, Any]:
    allowed = await _allowed_chats(principal, session)
    rows = await list_conversations(
        session,
        limit=limit + 1,
        offset=offset,
        allowed_chat_ids=allowed,
        # Фильтр только для ленты: бейдж ниже считает только активные беседы,
        # чтобы завершённая не крутила счётчик вкладки.
        closed=None if state == "all" else state == "closed",
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    unread_map, unread_total = await unread_by_chat(
        session,
        actor_telegram_id=int(principal.tg_id),
        allowed_chat_ids=allowed,
    )
    metadata = await transcript_metadata(
        session,
        [row.last_message for row in rows if row.last_message is not None],
    )
    items = []
    for row in rows:
        last = row.last_message
        items.append(
            {
                "chat_id": row.chat_id,
                "title": row.title,
                "active": row.active,
                "closed": row.closed,
                "message_count": row.message_count,
                "unread": int(unread_map.get(row.chat_id, 0)),
                "last_text": row.last_text,
                "last_sent_at": stamp(row.last_sent_at),
                "last_message": {
                    **transcript_row(last),
                    **metadata[last.id],
                }
                if last is not None
                else None,
            }
        )
    return {
        "items": items,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        # Итог по всем доступным чатам, а не по странице: бейдж вкладки не должен
        # зависеть от пагинации.
        "unread_total": unread_total,
    }


@router.get("/conversations/unread")
async def conversations_unread(
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    """Счётчик для красного бейджа на вкладке — суммирует все доступные беседы."""
    counts, total = await unread_by_chat(
        session,
        actor_telegram_id=int(principal.tg_id),
        allowed_chat_ids=await _allowed_chats(principal, session),
    )
    return {
        "total": total,
        "items": [{"chat_id": chat_id, "unread": unread} for chat_id, unread in counts.items()],
    }


@router.patch("/conversations/{chat_id}")
async def set_chat_state(
    chat_id: int,
    payload: ChatStateIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    """Завершить беседу или вернуть её в активные.

    Пишет ``closed_at`` — признак ленты мини-аппа: беседа уходит из активных,
    бейдж вкладки её не считает. Клиентская группа остаётся активной для бота:
    чтение и отправка работают, входящее сообщение клиента возвращает беседу,
    а ``active`` (выключатель группы для бота) здесь не меняется.
    """
    group = await _require_chat(principal, session, chat_id, lock=True)
    was_closed = group.closed_at is not None
    if was_closed == payload.closed:
        return {"chat_id": int(group.chat_id), "closed": bool(payload.closed)}
    group.closed_at = datetime.now(UTC) if payload.closed else None
    await record_admin_mutation(
        session,
        action="miniapp_chat_state",
        entity_type="client_group",
        entity_id=str(chat_id),
        actor_telegram_id=int(principal.tg_id),
        previous_state={"closed": was_closed},
        new_state={"closed": bool(payload.closed)},
    )
    await commit_or_flush(session)
    log_action(
        principal,
        f"{'chat_close' if payload.closed else 'chat_reopen'} chat_id={chat_id}",
    )
    return {"chat_id": int(group.chat_id), "closed": bool(payload.closed)}


@router.get("/conversations/{chat_id}/messages")
async def conversation_messages(
    chat_id: int,
    principal: Staff,
    session: SessionDep,
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    group = await _require_chat(principal, session, chat_id)
    rows = await load_transcript(
        session, chat_id=chat_id, before_id=before_id, limit=limit + 1
    )
    has_more = len(rows) > limit
    rows = rows[-limit:]
    metadata = await transcript_metadata(session, rows)
    chat_employee_id = await suggested_employee_id(session, int(group.chat_id))
    return {
        "items": [{**transcript_row(row), **metadata[row.id]} for row in rows],
        "has_more": has_more,
        "chat": {
            "chat_id": group.chat_id,
            "title": group.title or "",
            "active": group.active,
            "closed": group.closed_at is not None,
            "suggested_employee_id": chat_employee_id,
        },
    }


@router.post("/conversations/{chat_id}/read")
async def mark_read(
    chat_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    """Личная метка прочтения: сбрасывается только для открывшего беседу."""
    await _require_chat(principal, session, chat_id)
    last_id = await mark_chat_read(
        session,
        chat_id=chat_id,
        actor_telegram_id=int(principal.tg_id),
    )
    await commit_or_flush(session)
    log_action(principal, f"client_read chat_id={chat_id}")
    return {"last_read_message_id": last_id}


@router.post("/conversations/{chat_id}/messages")
async def send_reply(
    chat_id: int,
    payload: ReplyIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    """Return the durable delivery state, not an optimistic 'sent'."""
    await _require_chat(principal, session, chat_id, sending=True)
    try:
        text_length = len(payload.text.encode("utf-16-le")) // 2
        payload.dedupe_key.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(status_code=422, detail="Некорректная кодировка текста или ключа.") from exc
    if (
        not payload.text.strip()
        or text_length > 4096
        or not payload.dedupe_key.strip()
        or len(payload.dedupe_key) > 128
        or "\x00" in payload.text
        or "\x00" in payload.dedupe_key
    ):
        raise HTTPException(
            status_code=422,
            detail="Непустой текст до 4096 символов и ключ до 128 символов обязательны.",
        )
    try:
        row = await record_outbound_reply(
            session,
            chat_id=chat_id,
            text=payload.text,
            actor_telegram_id=principal.tg_id,
            dedupe_key=payload.dedupe_key,
        )
    except ReplyConflict as exc:
        raise HTTPException(
            status_code=409, detail="Этот ключ уже использован для другого текста."
        ) from exc
    except ConversationUnavailable as exc:
        raise HTTPException(
            status_code=409, detail="Беседа недоступна для отправки."
        ) from exc
    metadata = await transcript_metadata(session, [row])
    log_action(principal, f"client_reply chat_id={chat_id}")
    return {"message": {**transcript_row(row), **metadata[row.id]}}
