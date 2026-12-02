"""Клиентские беседы: лента из транскрипта и ответ сотрудника от имени бота."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.miniapp.deps import SessionDep, Staff, TelegramDep
from app.miniapp.principal import DENIED, log_action
from app.miniapp.readmodel import employee_group_chat_ids
from app.miniapp.schemas import ReplyIn
from app.miniapp.serialize import stamp, transcript_row
from app.services import admin_service
from app.services.client_transcript_service import (
    list_conversations,
    load_transcript,
    record_outbound_reply,
)

router = APIRouter()


async def _allowed_chats(principal: Staff, session: Any) -> set[int] | None:
    """Владелец видит все группы, сотрудник — только те, где у него были заявки."""
    if principal.role == "owner":
        return None
    if principal.employee_id is None:
        return set()
    return await employee_group_chat_ids(session, int(principal.employee_id))


def _forbidden() -> HTTPException:
    return HTTPException(status_code=403, detail=DENIED)


@router.get("/conversations")
async def conversations(
    principal: Staff,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    allowed = await _allowed_chats(principal, session)
    items: list[dict[str, Any]] = []
    for row in await list_conversations(session, limit=limit):
        if allowed is not None and row.chat_id not in allowed:
            continue
        items.append(
            {
                "chat_id": row.chat_id,
                "title": row.title,
                "active": row.active,
                "message_count": row.message_count,
                "last_text": row.last_text,
                "last_sent_at": stamp(row.last_sent_at),
            }
        )
    bound = {int(group.chat_id) for group in await admin_service.list_client_groups(session)}
    for chat_id in sorted(bound - {item["chat_id"] for item in items}):
        if allowed is not None and chat_id not in allowed:
            continue
        items.append(
            {
                "chat_id": chat_id,
                "title": "",
                "active": True,
                "message_count": 0,
                "last_text": None,
                "last_sent_at": None,
            }
        )
    return {"items": items}


@router.get("/conversations/{chat_id}/messages")
async def conversation_messages(
    chat_id: int,
    principal: Staff,
    session: SessionDep,
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    allowed = await _allowed_chats(principal, session)
    if allowed is not None and chat_id not in allowed:
        raise _forbidden()
    rows = await load_transcript(session, chat_id=chat_id, before_id=before_id, limit=limit)
    return {"items": [transcript_row(row) for row in rows]}


@router.post("/conversations/{chat_id}/messages")
async def send_reply(
    chat_id: int,
    payload: ReplyIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Исходящее сообщение ботом в клиентскую группу, идемпотентно по dedupe_key."""
    allowed = await _allowed_chats(principal, session)
    if allowed is not None and chat_id not in allowed:
        raise _forbidden()
    row = await record_outbound_reply(
        session,
        chat_id=chat_id,
        text=payload.text,
        actor_telegram_id=principal.tg_id,
        dedupe_key=f"{principal.tg_id}:{payload.dedupe_key}",
        telegram=telegram,
    )
    log_action(principal, f"client_reply chat_id={chat_id}")
    return {"message": transcript_row(row)}
