"""Очередь публикации в канал от MTProto-аккаунта. Исполняет tg-runtime."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_api_token
from app.db.models import ParserStatus, ParserTask, ParserTaskType
from app.db.session import get_db

router = APIRouter(
    prefix="/publish",
    tags=["publish"],
    dependencies=[Depends(require_api_token)],
)


class CheckIn(BaseModel):
    ref: str = Field(min_length=1, max_length=128)


class MessageIn(BaseModel):
    chat_id: int
    text: str = Field(min_length=1, max_length=20000)
    dedupe_key: str | None = Field(default=None, max_length=200)


def _task_out(task: ParserTask) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "status": task.status.value if isinstance(task.status, ParserStatus) else str(task.status),
        "error": task.error_text,
        "chat_id": task.result_chat_id,
        "title": task.result_title,
        "message_id": task.result_message_id,
    }


async def _enqueue(
    session: AsyncSession,
    *,
    ref: str,
    text: str | None,
    dedupe_key: str | None,
) -> ParserTask:
    if dedupe_key:
        existing = await session.scalar(
            select(ParserTask).where(ParserTask.dedupe_key == dedupe_key)
        )
        if existing is not None:
            return existing
    task = ParserTask(
        task_type=ParserTaskType.channel_publish,
        status=ParserStatus.new,
        max_attempts=1,
        target_ref=ref,
        payload_text=text,
        dedupe_key=dedupe_key,
    )
    session.add(task)
    await session.flush()
    return task


@router.post("/checks", status_code=202)
async def enqueue_check(payload: CheckIn, session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    task = await _enqueue(session, ref=payload.ref.strip(), text=None, dedupe_key=None)
    return {"task_id": task.id}


@router.post("/messages", status_code=202)
async def enqueue_message(
    payload: MessageIn, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    task = await _enqueue(
        session,
        ref=str(payload.chat_id),
        text=payload.text,
        dedupe_key=payload.dedupe_key,
    )
    return {"task_id": task.id}


@router.get("/tasks/{task_id}")
async def read_task(task_id: int, session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    task = await session.get(ParserTask, task_id)
    if task is None or task.task_type != ParserTaskType.channel_publish:
        raise HTTPException(status_code=404, detail="task_not_found")
    return _task_out(task)
