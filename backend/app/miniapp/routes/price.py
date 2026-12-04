"""Прайс Mini App: реестр каналов, сбор, проверка и штатная публикация."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import AdminAuditLog, PriceListDraft, Supplier
from app.db.unit_of_work import commit_or_flush
from app.miniapp import labels
from app.miniapp.deps import Owner, SessionDep, Staff, TelegramDep
from app.miniapp.errors import service_errors
from app.miniapp.principal import log_action
from app.miniapp.schemas import PriceChannelIn, PublishChannelIn
from app.miniapp.serialize import scrub_secrets, stamp
from app.services import (
    admin_service,
    parser_client,
    price_service,
    publish_channel_service,
)
from app.services.audit_service import record_admin_mutation
from app.telegram.client import TelegramClientProtocol
from app.telegram.jobs_router import _run_locked
from app.templates.messages_ru import render_template

router = APIRouter(prefix="/price")
SourceKey = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$")]
_DELETE_ACTION = "miniapp_price_channel_delete"


class ChannelSupplierIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_id: int = Field(gt=0, strict=True)


class SupplierBotPatchIn(BaseModel):
    """Подмножество patch-полей парсера: паспорт ленты правке из мини-аппа не подлежит."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    backend_supplier_id: int | None = Field(default=None, gt=0)
    archive: bool | None = None


def _parser_error(exc: parser_client.ParserClientError) -> HTTPException:
    status = exc.status_code if exc.status_code in {400, 404, 409, 422, 429} else 502
    detail = parser_client.public_error_detail(exc.detail)
    fallback = {
        400: "Парсер отклонил параметры запроса.",
        404: "Объект в парсере не найден.",
        409: "Операция недоступна в текущем состоянии парсера.",
        422: "Некорректные параметры запроса к парсеру.",
        429: "Парсер ограничил частоту запросов. Повторите позже.",
    }.get(status, labels.UI_TEXTS["parser_unavailable"])
    return HTTPException(status_code=status, detail=detail or fallback)


async def _find_channel(channel_id: int) -> parser_client.ParserChannel | None:
    """The path ID is the parser registry PK; never use it as a Telegram ID."""
    try:
        rows = await parser_client.list_channels()
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    return next((row for row in rows if row.id == channel_id), None)


async def _require_channel(channel_id: int) -> parser_client.ParserChannel:
    row = await _find_channel(channel_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Канал не найден.")
    return row


@router.get("/channels")
async def channels(_: Owner, session: SessionDep) -> dict[str, Any]:
    try:
        rows = await parser_client.list_channels()
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    suppliers = await session.scalars(
        select(Supplier).where(Supplier.price_channel_id.is_not(None))
    )
    bound = {supplier.price_channel_id: supplier for supplier in suppliers}
    items = []
    for row in rows:
        supplier = bound.get(row.channel_id)
        items.append({
            "id": row.id,
            "channel_id": row.channel_id,
            "username": row.username,
            "title": row.title,
            "purpose": row.purpose,
            "status": row.status,
            "is_active": row.is_active,
            "error_text": (
                parser_client.public_error_detail(row.error_text)
                or "Ошибка канала; подробности в серверных логах."
            ) if row.error_text else None,
            "supplier_id": supplier.id if supplier else None,
            "supplier_name": supplier.name if supplier else None,
        })
    return {"items": items}


@router.post("/channels")
async def add_channel(payload: PriceChannelIn, principal: Owner) -> dict[str, Any]:
    try:
        row = await parser_client.add_channel(payload.channel)
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    log_action(principal, f"price_channel_add id={row.id}")
    # Parser resolves the Telegram ID asynchronously. Do not pretend registration
    # alone makes this a supplier price source; bind explicitly once it is active.
    return {
        "id": row.id, "status": row.status, "outcome": "registered",
        "requires_binding": True,
        "bot_text": "Канал добавлен. Дождитесь статуса active и привяжите поставщика.",
    }


@router.post("/channels/{channel_id}/supplier")
async def bind_channel_supplier(
    channel_id: int, payload: ChannelSupplierIn, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    row = await _require_channel(channel_id)
    if row.channel_id is None or not row.is_active or row.status != "active":
        raise HTTPException(status_code=409, detail=render_template("admin_channel_not_ready"))
    if row.purpose != "supplier_price_source":
        raise HTTPException(status_code=409, detail="Канал не является источником прайса.")
    try:
        with service_errors(supplier_id=payload.supplier_id):
            supplier = await admin_service.bind_supplier_price_channel(
                session, supplier_id=payload.supplier_id,
                channel_id=row.channel_id, username=row.username or row.title,
            )
    except admin_service.PriceChannelBusyError as exc:
        raise HTTPException(status_code=409, detail=render_template("admin_channel_taken")) from exc
    await commit_or_flush(session)
    log_action(principal, f"price_channel_bind id={channel_id} supplier_id={supplier.id}")
    return {
        "outcome": "bound", "id": channel_id, "channel_id": row.channel_id,
        "supplier_id": supplier.id, "supplier_name": supplier.name,
        "bot_text": labels.UI_TEXTS["saved"],
    }


@router.delete("/channels/{channel_id}/supplier")
async def unbind_channel_supplier(
    channel_id: int, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    row = await _require_channel(channel_id)
    count = 0
    if row.channel_id is not None:
        count = await admin_service.unbind_suppliers_by_price_channel(session, row.channel_id)
    await commit_or_flush(session)
    log_action(principal, f"price_channel_unbind id={channel_id}")
    return {"outcome": "unbound", "unbound": count, "bot_text": labels.UI_TEXTS["saved"]}


@router.delete("/channels/{channel_id}")
async def delete_channel(channel_id: int, principal: Owner, session: SessionDep) -> dict[str, Any]:
    row = await _find_channel(channel_id)
    # Persist the ID translation before the remote destructive call. If parser
    # deletion succeeds but backend commit fails, the same DELETE can finish
    # cleanup even after process restart. A completed marker must NOT unbind a
    # supplier subsequently attached to a newly registered copy of the channel.
    if row is not None:
        telegram_id = row.channel_id
        await record_admin_mutation(
            session, action=_DELETE_ACTION, entity_type="parser_channel",
            entity_id=str(channel_id), actor_telegram_id=principal.tg_id,
            new_state={"telegram_channel_id": telegram_id}, outcome="pending",
        )
        await commit_or_flush(session)
    else:
        marker = await session.scalar(
            select(AdminAuditLog).where(
                AdminAuditLog.action == _DELETE_ACTION,
                AdminAuditLog.entity_type == "parser_channel",
                AdminAuditLog.entity_id == str(channel_id),
            ).order_by(AdminAuditLog.id.desc()).limit(1)
        )
        state = marker.new_state if marker is not None else None
        if not state or state.get("outcome") != "pending":
            return {
                "outcome": "already_missing", "unbound": 0,
                "cleanup_verified": bool(state and state.get("outcome") == "deleted"),
                "bot_text": "Канал уже отсутствует в парсере.",
            }
        telegram_id = state.get("telegram_channel_id")
    try:
        await parser_client.delete_channel(channel_id)
    except parser_client.ParserClientError as exc:
        # A confirmed 404 is idempotent success, including a lost DELETE response.
        # Transport errors / 5xx are ambiguous: keep bindings and the retry marker.
        if exc.status_code != 404:
            raise _parser_error(exc) from exc
    try:
        unbound = 0
        if telegram_id is not None:
            unbound = await admin_service.unbind_suppliers_by_price_channel(session, int(telegram_id))
        await record_admin_mutation(
            session, action=_DELETE_ACTION, entity_type="parser_channel",
            entity_id=str(channel_id), actor_telegram_id=principal.tg_id,
            new_state={"telegram_channel_id": telegram_id, "unbound": unbound},
            outcome="deleted",
        )
        await commit_or_flush(session)
    except SQLAlchemyError as exc:
        await session.rollback()
        logger.warning("Mini App channel cleanup pending registry_id={}", channel_id)
        raise HTTPException(status_code=503, detail={
            "outcome": "cleanup_pending", "parser_deleted": True, "retry_safe": True,
            "bot_text": "Канал удалён в парсере, но привязка ещё не очищена. Повторите удаление.",
        }) from exc
    log_action(principal, f"price_channel_delete {channel_id}")
    return {
        "outcome": "deleted", "unbound": unbound, "cleanup_verified": True,
        "bot_text": "Канал удалён, привязки поставщиков очищены.",
    }


@router.get("/parser-status")
async def parser_status(_: Owner, session: SessionDep) -> dict[str, Any]:
    ready, details = await parser_client.fetch_parser_ready()
    stale_bound = await price_service.count_stale_bound_channels(session)
    return {
        "ready": ready,
        "details": scrub_secrets(details),
        "error_text": details.get("error_text") if not ready else None,
        "stale": bool(details.get("stale") or not ready or stale_bound),
        "unparsed_raw_prices": await price_service.count_unparsed_raw_prices_all(session),
        "stale_bound_channels": stale_bound,
    }


async def _publish_rows(session: AsyncSession, *, active_only: bool = False) -> list[Any]:
    await publish_channel_service.seed_publish_channels_from_env(session)
    rows = await publish_channel_service.list_publish_channels(session, active_only=active_only)
    await commit_or_flush(session)
    return rows


@router.get("/publish-channels")
async def publish_channels(_: Owner, session: SessionDep) -> dict[str, Any]:
    rows = await _publish_rows(session)
    return {
        "items": [
            {
                "id": row.id, "chat_id": row.chat_id, "title": row.title,
                "source": row.source, "active": row.active, "updated_at": stamp(row.updated_at),
            }
            for row in rows
        ]
    }


@router.post("/publish-channels")
async def add_publish_channel(
    payload: PublishChannelIn, principal: Owner, session: SessionDep, telegram: TelegramDep,
) -> dict[str, Any]:
    with service_errors():
        row = await publish_channel_service.add_publish_channel(
            session, telegram=telegram, chat_id=payload.chat_id, title=payload.title,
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


def _draft_header(draft: PriceListDraft) -> dict[str, Any]:
    return {
        "id": draft.id, "status": draft.status,
        "created_at": stamp(draft.generated_at), "approved_at": stamp(draft.approved_at),
    }


def _price_json(value: Any, key: str = "") -> Any:
    """Legacy JSONB may contain numeric money; the Mini App always sends strings."""
    if isinstance(value, Decimal) or (
        value is not None and key in {
            "our_price", "min_price", "price", "purchase", "alt_purchase", "markup",
        }
    ):
        return str(value)
    if isinstance(value, dict):
        return {k: _price_json(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_price_json(v) for v in value]
    return value


async def _draft_preview(session: AsyncSession, draft: PriceListDraft) -> dict[str, Any]:
    result = {
        "draft": _draft_header(draft),
        "items": _price_json(scrub_secrets(draft.items or [])),
        "review_sources": _price_json(scrub_secrets(draft.review_sources or [])),
        "changes_text": await price_service.draft_change_block(session, draft),
        "can_approve": draft.status == "pending",
        "can_reject": draft.status == "pending",
        "publication_via_outbox": get_settings().price_publish_via_outbox,
    }
    result["publication_targets"] = [
        {"chat_id": row.chat_id, "title": row.title or str(row.chat_id)}
        for row in await _publish_rows(session, active_only=True)
    ]
    return result


@router.get("/drafts")
async def drafts(
    _: Owner, session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    rows = list((await session.scalars(
        select(PriceListDraft).order_by(PriceListDraft.id.desc()).offset(offset).limit(limit + 1)
    )).all())
    return {
        "items": [
            {**_draft_header(row), "item_count": len(row.items or [])}
            for row in rows[:limit]
        ],
        "has_more": len(rows) > limit,
    }


@router.get("/drafts/{draft_id}")
async def draft_preview(draft_id: int, _: Owner, session: SessionDep) -> dict[str, Any]:
    draft = await session.get(PriceListDraft, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="Прайс не найден.")
    return await _draft_preview(session, draft)


@router.get("/current")
async def current_price(principal: Staff, session: SessionDep) -> dict[str, Any]:
    # Reuse the bot's latest-approved selection AND its age policy.
    loaded = await price_service._latest_approved_for_browse(session)
    if loaded is None:
        return {"draft": None, "items": [], "stale": False, "outcome": "not_found"}
    draft, stale = loaded
    if principal.role == "owner":
        result = await _draft_preview(session, draft)
    else:
        # Explicit allowlist also protects against purchase/source fields in old drafts.
        items = [] if stale else [
            {key: str(item[key]) if item.get(key) is not None else None
             for key in ("sku_key", "title", "our_price", "currency")}
            for item in (draft.items or []) if isinstance(item, dict)
        ]
        result = {"draft": _draft_header(draft), "items": items}
    result.update({"stale": stale, "outcome": "stale" if stale else "ok"})
    if stale:
        result["bot_text"] = "Прайс устарел. Клиенту этот прайс уже нельзя отдавать."
    return result


def _draft_outcome(outcome: str, draft_id: int) -> JSONResponse:
    from app.handlers.admin_menu import _latest_approval_notice

    if outcome == "rejected":
        text = render_template("price_rejected", draft_id=draft_id)
    elif outcome == "not_found":
        text = render_template("price_draft_not_found", draft_id=draft_id)
    else:
        text = _latest_approval_notice(outcome, draft_id)
    status = {"not_found": 404, "already_processed": 409, "delivery_unavailable": 409}.get(outcome, 200)
    known = {"approved", "approved_partial", "approved_queued", "rejected",
             "not_found", "already_processed", "delivery_unavailable"}
    if outcome not in known:
        status, text = 502, "Неизвестный результат обработки прайса. Обновите карточку."
    body = {"outcome": outcome, "bot_text": text}
    if status >= 400:
        body["detail"] = text
    return JSONResponse(status_code=status, content=body)


@router.post("/drafts/{draft_id}/approve")
async def approve_draft(
    draft_id: int, principal: Owner, session: SessionDep, telegram: TelegramDep
) -> JSONResponse:
    outcome = await price_service.approve_price_draft(
        session, draft_id=draft_id, employee_id=principal.employee_id,
        approver_telegram_id=principal.tg_id, telegram=telegram,
    )
    # This commits the atomic approval, publication outbox, audit AND replay of
    # unresolved requests. Never replace it with approve_latest_pending_draft.
    await commit_or_flush(session)
    log_action(principal, f"price_draft_approve id={draft_id} outcome={outcome}")
    return _draft_outcome(outcome, draft_id)


@router.post("/drafts/{draft_id}/reject")
async def reject_draft(draft_id: int, principal: Owner, session: SessionDep) -> JSONResponse:
    outcome = await price_service.reject_price_draft(
        session, draft_id=draft_id, employee_id=principal.employee_id,
        approver_telegram_id=principal.tg_id,
    )
    await commit_or_flush(session)
    log_action(principal, f"price_draft_reject id={draft_id} outcome={outcome}")
    return _draft_outcome(outcome, draft_id)


@router.post("/morning-price")
async def run_morning_price(principal: Owner, session: SessionDep) -> dict[str, Any]:
    """Same manual backfill + full-history build as the bot, under the same lock."""
    from app.handlers.admin_menu import (
        _MANUAL_MORNING_PRICE_TIMEOUT,
        _morning_price_result_text,
        _pull_bound_channel_posts,
    )
    from app.jobs import run_morning_price as job

    async def runner(locked_session: AsyncSession, telegram: TelegramClientProtocol) -> dict[str, Any]:
        complete, note = await _pull_bound_channel_posts(locked_session)
        if not complete:
            return {"status": "error", "reason": ["backfill_incomplete"], "parser_pull": note}
        result = await job(locked_session, telegram, full_history=True)
        return {**result, "parser_pull": note} if note else result

    try:
        result = await asyncio.wait_for(
            _run_locked(session, "morning-price", runner), timeout=_MANUAL_MORNING_PRICE_TIMEOUT
        )
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail="Сбор прайса не уложился в лимит ожидания.") from exc
    await commit_or_flush(session)
    log_action(principal, "run_morning_price")
    return {"result": result, "bot_text": _morning_price_result_text(result)}


@router.get("/supplier-bots")
async def supplier_bots(_: Owner, session: SessionDep) -> dict[str, Any]:
    """Видеть привязку нужно и при выключенном приёме: пустой экран не объясняет причину."""
    disabled = not get_settings().supplier_bot_ingest_enabled
    try:
        rows = await parser_client.list_bot_sources()
    except parser_client.ParserClientError as exc:
        if disabled:
            return {"items": await _local_bot_rows(session), "disabled": True, "local_only": True}
        raise _parser_error(exc) from exc
    return {"items": scrub_secrets(rows), "disabled": disabled}


async def _local_bot_rows(session: AsyncSession) -> list[dict[str, Any]]:
    """Что знает бэкенд о ботах, когда парсер недоступен: строки ``suppliers``."""
    result = await session.scalars(
        select(Supplier)
        .where(Supplier.bot_source_key.is_not(None))
        .order_by(Supplier.id)
    )
    return [
        {
            "source_key": row.bot_source_key,
            "bot_title": row.name,
            "backend_supplier_id": row.id,
            "bot_peer_id": row.bot_peer_id,
            "enabled": bool(row.bot_enabled),
            "feed_mode": None,
            "peer_resolve_state": None,
            "local_only": True,
        }
        for row in result.all()
    ]


def _bot_patch_body(payload: SupplierBotPatchIn) -> dict[str, Any]:
    body = {key: value for key, value in payload.model_dump().items() if value is not None}
    if not body:
        raise HTTPException(status_code=422, detail="Нечего менять.")
    return body


async def _mirror_bot_state(
    session: AsyncSession,
    *,
    source_key: str,
    remote: dict[str, Any],
) -> None:
    """Локальное зеркало привязки: бизнес-канал читает ``suppliers``, а не парсер."""
    from app.handlers.admin_bot_sources import _clear_bot_binding

    previous = await session.scalar(
        select(Supplier).where(Supplier.bot_source_key == source_key)
    )
    supplier_id = remote.get("backend_supplier_id")
    target = None if supplier_id is None else await session.get(Supplier, int(supplier_id))
    if target is None:
        if previous is not None:
            _clear_bot_binding(previous)
        return
    if previous is not None and previous.id != target.id:
        _clear_bot_binding(previous)
    target.bot_source_key = source_key
    target.bot_peer_id = remote.get("bot_peer_id")
    target.bot_enabled = bool(remote.get("enabled"))


@router.get("/supplier-bots/{source_key}")
async def supplier_bot_detail(source_key: SourceKey, _: Owner) -> dict[str, Any]:
    try:
        source = await parser_client.get_bot_source(source_key=source_key)
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    return {"source": scrub_secrets(source)}


@router.patch("/supplier-bots/{source_key}")
async def supplier_bot_patch(
    source_key: SourceKey,
    payload: SupplierBotPatchIn,
    principal: Owner,
    session: SessionDep,
) -> dict[str, Any]:
    """Правка существующего источника: привязка, включение, архив.

    Создание остаётся в меню бота — там источник получает паспорт ленты.
    """
    body = _bot_patch_body(payload)
    try:
        remote = await parser_client.patch_bot_source(source_key, body)
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    await _mirror_bot_state(session, source_key=source_key, remote=remote)
    await record_admin_mutation(
        session,
        action="miniapp_supplier_bot_patch",
        entity_type="supplier_bot_source",
        entity_id=source_key,
        actor_telegram_id=int(principal.tg_id),
        new_state={key: value for key, value in body.items() if key != "feed"},
    )
    await commit_or_flush(session)
    log_action(principal, f"supplier_bot_patch source_key={source_key}")
    return {"source": scrub_secrets(remote)}


@router.post("/supplier-bots/{source_key}/resolve-peer")
async def supplier_bot_resolve_peer(
    source_key: SourceKey,
    principal: Owner,
    session: SessionDep,
) -> dict[str, Any]:
    try:
        remote = await parser_client.resolve_bot_peer(source_key=source_key)
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    await _mirror_bot_state(session, source_key=source_key, remote=remote)
    await commit_or_flush(session)
    log_action(principal, f"supplier_bot_resolve_peer source_key={source_key}")
    return {"source": scrub_secrets(remote)}


@router.post("/supplier-bots/{source_key}/collect")
async def collect_supplier_bot(source_key: SourceKey, principal: Owner) -> JSONResponse:
    """Request the configured feed snapshot only: no arbitrary text/callback clicks.

    The standard supplier_bot_sync job imports ready snapshots into draft building.
    Pending means queued in the parser, not that prices have already been imported.
    """
    if not get_settings().supplier_bot_ingest_enabled:
        raise HTTPException(status_code=409, detail="Приём ленты выключен.")
    try:
        result = await parser_client.request_feed_snapshot(source_key=source_key)
    except parser_client.ParserClientError as exc:
        raise _parser_error(exc) from exc
    outcome = result.get("status")
    if outcome not in {"ready", "pending"}:
        raise HTTPException(status_code=502, detail="Неизвестный результат сбора ленты.")
    log_action(principal, f"supplier_bot_collect source_key={source_key}")
    return JSONResponse(status_code=202 if outcome == "pending" else 200, content={
        "outcome": outcome, "result": scrub_secrets(result),
        "bot_text": "Снимок готов к приёму." if outcome == "ready" else "Сбор ленты поставлен в очередь.",
    })
