"""Ошибки системы: dead letters inbox/outbox с повтором и закрытием."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Path, Query

from app.db.unit_of_work import commit_or_flush
from app.miniapp import labels
from app.miniapp.deps import Owner, SessionDep
from app.miniapp.errors import service_errors
from app.miniapp.principal import log_action
from app.miniapp.schemas import CloseIn, ConfirmIn
from app.services import dlq_service

router = APIRouter()


def _outcome_text(outcome: str, *, closed: bool = False) -> str:
    if outcome in ("replayed", "resolved"):
        return labels.UI_TEXTS["closed" if closed else "replayed"]
    return labels.UI_TEXTS["row_closed"]


@router.get("/dead-letters")
async def dead_letters(_: Owner, session: SessionDep, limit: int = Query(default=8, ge=1, le=50)) -> dict[str, Any]:
    return await dlq_service.list_open_failures(session, limit=limit)


@router.post("/dead-letters/inbox/{row_id}/replay")
async def replay_inbox(row_id: int, principal: Owner, session: SessionDep) -> dict[str, Any]:
    outcome = await dlq_service.replay_inbox(
        session, row_id, actor_telegram_id=principal.tg_id
    )
    await commit_or_flush(session)
    log_action(principal, f"dlq_replay inbox {row_id}")
    return {"outcome": outcome, "bot_text": _outcome_text(outcome)}


@router.post("/dead-letters/outbox/{row_id}/replay")
async def replay_outbox(
    row_id: int, payload: ConfirmIn, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    with service_errors():
        outcome = await dlq_service.replay_outbox(
            session, row_id, actor_telegram_id=principal.tg_id, confirmed=payload.confirmed
        )
    await commit_or_flush(session)
    log_action(principal, f"dlq_replay outbox {row_id}")
    return {"outcome": outcome, "bot_text": _outcome_text(outcome)}


@router.post("/dead-letters/{queue}/{row_id}/close")
async def close_row(
    principal: Owner,
    session: SessionDep,
    queue: str = Path(pattern="^(inbox|outbox)$"),
    row_id: int = Path(ge=1),
    payload: CloseIn | None = None,
) -> dict[str, Any]:
    outcome = await dlq_service.resolve_row(
        session,
        queue=queue,
        row_id=row_id,
        actor_telegram_id=principal.tg_id,
        reason=(payload.reason if payload is not None else None) or "operator_resolved",
    )
    await commit_or_flush(session)
    log_action(principal, f"dlq_close {queue} {row_id}")
    return {"outcome": outcome, "bot_text": _outcome_text(outcome, closed=True)}
