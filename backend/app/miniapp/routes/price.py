"""Прайс: каналы парсера, статус парсера, каналы публикации, запуск утреннего прайса."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.db.unit_of_work import commit_or_flush
from app.miniapp import labels
from app.miniapp.deps import Owner, SessionDep, TelegramDep
from app.miniapp.errors import service_errors
from app.miniapp.principal import log_action
from app.miniapp.schemas import PriceChannelIn, PublishChannelIn
from app.miniapp.serialize import scrub_secrets, stamp
from app.services import parser_client, price_service, publish_channel_service
from app.telegram.jobs_router import _run_locked

router = APIRouter(prefix="/price")

def _parser_error() -> HTTPException:
    return HTTPException(status_code=502, detail=labels.UI_TEXTS["parser_unavailable"])


@router.get("/channels")
async def channels(_: Owner) -> dict[str, Any]:
    try:
        rows = await parser_client.list_channels()
    except parser_client.ParserClientError as exc:
        raise _parser_error() from exc
    return {
        "items": [
            {
                "id": row.id,
                "channel_id": row.channel_id,
                "username": row.username,
                "title": row.title,
                "purpose": row.purpose,
                "status": row.status,
                "is_active": row.is_active,
                "error_text": row.error_text,
            }
            for row in rows
        ]
    }


@router.post("/channels")
async def add_channel(payload: PriceChannelIn, principal: Owner) -> dict[str, Any]:
    try:
        row = await parser_client.add_channel(payload.channel)
    except parser_client.ParserClientError as exc:
        raise _parser_error() from exc
    log_action(principal, f"price_channel_add {payload.channel}")
    return {"id": row.id, "status": row.status, "bot_text": labels.UI_TEXTS["saved"]}


@router.delete("/channels/{channel_id}")
async def delete_channel(channel_id: int, principal: Owner) -> dict[str, Any]:
    try:
        await parser_client.delete_channel(channel_id)
    except parser_client.ParserClientError as exc:
        raise _parser_error() from exc
    log_action(principal, f"price_channel_delete {channel_id}")
    return {"bot_text": labels.UI_TEXTS["saved"]}


@router.get("/parser-status")
async def parser_status(_: Owner, session: SessionDep) -> dict[str, Any]:
    """Готов ли парсер и сколько цен ещё не разобрано — только существующие счётчики."""
    ready, details = await parser_client.fetch_parser_ready()
    return {
        "ready": ready,
        "details": scrub_secrets(details),
        "unparsed_raw_prices": await price_service.count_unparsed_raw_prices_all(session),
        "stale_bound_channels": await price_service.count_stale_bound_channels(session),
    }


@router.get("/publish-channels")
async def publish_channels(_: Owner, session: SessionDep) -> dict[str, Any]:
    rows = await publish_channel_service.list_publish_channels(session)
    return {
        "items": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "title": row.title,
                "source": row.source,
                "active": row.active,
                "updated_at": stamp(row.updated_at),
            }
            for row in rows
        ]
    }


@router.post("/publish-channels")
async def add_publish_channel(
    payload: PublishChannelIn,
    principal: Owner,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    with service_errors():
        row = await publish_channel_service.add_publish_channel(
            session,
            telegram=telegram,
            chat_id=payload.chat_id,
            title=payload.title,
            created_by_telegram_id=principal.tg_id,
        )
    await commit_or_flush(session)
    log_action(principal, f"publish_channel_add chat_id={payload.chat_id}")
    return {"id": row.id, "bot_text": labels.UI_TEXTS["saved"]}


@router.post("/publish-channels/{channel_id}/toggle")
async def toggle_publish_channel(
    channel_id: int, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    with service_errors():
        row = await publish_channel_service.toggle_publish_channel(
            session, channel_id=channel_id, actor_telegram_id=principal.tg_id
        )
    if row is None:
        raise HTTPException(status_code=404, detail=labels.UI_TEXTS["not_found"])
    await commit_or_flush(session)
    return {"id": row.id, "active": row.active}


@router.post("/morning-price")
async def run_morning_price(principal: Owner, session: SessionDep) -> dict[str, Any]:
    """Запуск утреннего прайса через advisory lock и record_job_run — как у крона."""
    from app.handlers.admin_menu import _morning_price_result_text
    from app.jobs import run_morning_price as job

    result = await _run_locked(session, "morning-price", job)
    await commit_or_flush(session)
    log_action(principal, "run_morning_price")
    return {"result": result, "bot_text": _morning_price_result_text(result)}


@router.get("/supplier-bots")
async def supplier_bots(_: Owner, session: SessionDep) -> dict[str, Any]:
    """Боты поставщиков: только чтение, приём цен включён отдельным флагом."""
    if not get_settings().supplier_bot_ingest_enabled:
        return {"items": [], "disabled": True}
    rows = await parser_client.list_bot_sources()
    return {"items": scrub_secrets(rows)}
