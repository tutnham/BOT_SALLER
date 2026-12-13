"""Заявки: список, карточка, создание и действия — всё через существующие сервисы."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from typing import cast as typing_cast
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, cast, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import (
    ClientGroup,
    Employee,
    MiniAppSubmission,
    QuoteSource,
    Request,
    RequestBatch,
    RequestBatchStatus,
    RequestPriceSelection,
    RequestPriceState,
    RequestStatus,
    Supplier,
    TelegramOutbox,
)
from app.db.unit_of_work import caller_owns_transaction, commit_or_flush
from app.miniapp import labels
from app.miniapp.config_gate import feature_flags
from app.miniapp.deps import SessionDep, Staff, TelegramDep, load_request_for_principal
from app.miniapp.errors import service_errors
from app.miniapp.principal import require_rfq
from app.miniapp.readmodel import (
    deal_for_request,
    employee_group_chat_ids,
    published_client_price,
    request_quotes,
)
from app.miniapp.schemas import (
    BargainIn,
    BatchItemIn,
    BatchVersionIn,
    DealIn,
    RecheckIn,
    RequestCreateIn,
    SetPriceIn,
)
from app.miniapp.serialize import deal_row, quote_row, request_row
from app.services import batch_request_service
from app.services.deal_service import DealNoPriceSourceError, cancel_request
from app.services.price_actor_service import resolve_manual_price_supplier
from app.services.purchase_confirmation_service import confirm_purchase_for_request
from app.services.quote_service import upsert_quote
from app.services.recheck_service import RECHECK_HOURS_DEFAULT, schedule_recheck
from app.services.request_card_service import render_request_card
from app.services.request_service import create_request
from app.telegram.client import TelegramClientProtocol
from app.templates.messages_ru import render_template

router = APIRouter(prefix="/requests")

_TERMINAL = (RequestStatus.closed, RequestStatus.cancelled)


def _not_found(request_id: int) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail=render_template("request_not_found", request_id=request_id),
    )


def _denied_action() -> HTTPException:
    return HTTPException(
        status_code=403, detail=labels.UI_TEXTS["staff_action_required"]
    )


def _actions(request: Request) -> list[dict[str, str]]:
    """Те же кнопки, что в карточке бота, и тот же гейт по статусу и флагу RFQ."""
    if request.status in _TERMINAL:
        return []
    deal_button = {"key": "deal", "label": labels.BOT_LABELS["deal"]}
    cancel_button = {"key": "cancel", "label": labels.BOT_LABELS["cancel"]}
    if feature_flags()["supplier_rfq_enabled"]:
        return [
            {"key": "parser", "label": "Проверить парсер"},
            {"key": "cheaper", "label": labels.BOT_LABELS["cheaper"]},
            {"key": "bargain", "label": labels.BOT_LABELS["bargain"]},
            {"key": "recheck", "label": labels.BOT_LABELS["recheck"]},
            deal_button,
            cancel_button,
        ]
    items: list[dict[str, str]] = []
    if request.price_state != RequestPriceState.published.value:
        items.append({"key": "lookup", "label": labels.BOT_LABELS["lookup"]})
    items.append({"key": "parser", "label": "Проверить парсер"})
    items.extend([deal_button, cancel_button])
    return items


@asynccontextmanager
async def _atomic(session: AsyncSession) -> AsyncIterator[None]:
    """Services may flush, but only the route commits the complete operation."""
    token = caller_owns_transaction.set(True)
    try:
        yield
        await session.commit()
    except BaseException:
        await session.rollback()
        raise
    finally:
        caller_owns_transaction.reset(token)


async def _employee_id_or_403(
    session: AsyncSession, principal: Staff, fallback: int | None = None
) -> int:
    if principal.role == "owner":
        # No implicit assignment to an arbitrary employee, including for owners.
        employee_id = fallback
    else:
        employee_id = principal.employee_id
        if fallback is not None and fallback != employee_id:
            raise _denied_action()
    employee = (
        await session.get(Employee, employee_id) if employee_id is not None else None
    )
    if employee is None or not employee.active:
        raise _denied_action()
    return int(employee.id)


async def _locked_request(
    session: AsyncSession, principal: Staff, request_id: int
) -> Request:
    request = await load_request_for_principal(session, principal, request_id)
    if request is None:
        raise _not_found(request_id)
    # Publication takes its advisory lock before updating the Request row.
    # Use the same lock order to avoid a lookup/cancel vs publisher deadlock.
    from app.services.first_price_publication_service import lock_price_selection

    await lock_price_selection(session, request_id)
    request = await session.scalar(
        select(Request)
        .where(Request.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None or (
        principal.role != "owner" and request.employee_id != principal.employee_id
    ):
        raise _not_found(request_id)
    return request


@router.get("")
async def list_requests(
    principal: Staff,
    session: SessionDep,
    scope: str = Query(default="own", pattern="^(own|all)$"),
    q: str | None = Query(default=None, max_length=256),
    status: str = Query(default="open"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    stmt = select(Request)
    # Owners have no employee identity: their default view is explicitly all.
    effective_scope = "all" if principal.role == "owner" else "own"
    if principal.role != "owner":
        employee_id = await _employee_id_or_403(session, principal)
        stmt = stmt.where(Request.employee_id == employee_id)
    if status == "open":
        stmt = stmt.where(Request.status.notin_(_TERMINAL))
    elif status != "all":
        try:
            selected_status = RequestStatus(status)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="Неизвестный статус заявки"
            ) from exc
        stmt = stmt.where(Request.status == selected_status)
    if q and q.strip():
        term = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(
            or_(
                Request.source_text.ilike(f"%{term}%", escape="\\"),
                cast(Request.id, String) == q.strip().lstrip("#"),
            )
        )
    rows = list(
        await session.scalars(
            stmt.order_by(Request.id.desc()).limit(limit + 1).offset(offset)
        )
    )
    items = [
        request_row(
            row, client_price=await published_client_price(session, int(row.id))
        )
        for row in rows[:limit]
    ]
    return {
        "items": items,
        "scope": effective_scope,
        "limit": limit,
        "offset": offset,
        "has_more": len(rows) > limit,
    }


@router.post("")
async def create_request_route(
    payload: RequestCreateIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    async with _atomic(session):
        submission = None
        if payload.idempotency_key is not None:
            # Unique INSERT waits for a concurrent submit to commit/rollback. No
            # committed reservation exists without its business rows and response.
            digest = hashlib.sha256(
                json.dumps(
                    payload.model_dump(exclude={"idempotency_key"}),
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            inserted = await session.scalar(
                insert(MiniAppSubmission)
                .values(
                    actor_telegram_id=principal.tg_id,
                    idempotency_key=payload.idempotency_key,
                    payload_hash=digest,
                )
                .on_conflict_do_nothing(constraint="uq_miniapp_submission_actor_key")
                .returning(MiniAppSubmission.id)
            )
            submission = await session.scalar(
                select(MiniAppSubmission)
                .where(
                    MiniAppSubmission.actor_telegram_id == principal.tg_id,
                    MiniAppSubmission.idempotency_key == payload.idempotency_key,
                )
                .with_for_update()
            )
            if submission is None:
                raise RuntimeError("miniapp_submission_missing")
            if submission.payload_hash != digest:
                raise HTTPException(
                    status_code=409, detail="Ключ уже использован с другими данными"
                )
            if inserted is None:
                if submission.response_json is None:
                    raise HTTPException(
                        status_code=409, detail="Создание заявки ещё не завершено"
                    )
                return submission.response_json

        employee_id = await _employee_id_or_403(session, principal, payload.employee_id)
        allowed = None if principal.role == "owner" else await employee_group_chat_ids(session, employee_id)
        group_chat_id = payload.group_chat_id
        if group_chat_id is not None and allowed is not None and group_chat_id not in allowed:
            raise HTTPException(status_code=403, detail="Клиентская группа не назначена вам владельцем.")
        if group_chat_id is None:
            query = select(ClientGroup.chat_id).where(ClientGroup.active.is_(True))
            if allowed is not None:
                query = query.where(ClientGroup.chat_id.in_(allowed))
            groups = list(await session.scalars(query.limit(2)))
            if len(groups) != 1:
                raise HTTPException(
                    status_code=409, detail=labels.UI_TEXTS["group_required"]
                )
            group_chat_id = int(groups[0])
        group = await session.scalar(
            select(ClientGroup)
            .where(
                ClientGroup.chat_id == group_chat_id,
                ClientGroup.active.is_(True),
            )
            .with_for_update(read=True)
        )
        if group is None:
            raise HTTPException(
                status_code=403, detail="Выберите активную клиентскую группу"
            )
        with service_errors():
            if batch_request_service.should_use_batch_flow(payload.source_text):
                batch = await batch_request_service.create_draft_batch(
                    session,
                    group_chat_id=group_chat_id,
                    employee_id=employee_id,
                    source_text=payload.source_text,
                )
                result = {
                    "kind": "batch",
                    "batch_id": batch.id,
                    "version": batch.version,
                    **await _batch_detail(session, batch),
                }
            else:
                outcome = await create_request(
                    session,
                    group_chat_id=group_chat_id,
                    employee_id=employee_id,
                    source_text=payload.source_text,
                    telegram=telegram,
                )
                for row in outcome.requests:
                    await session.refresh(row)
                result = {
                    "kind": "requests",
                    "request_id": outcome.requests[0].id
                    if len(outcome.requests) == 1
                    else None,
                    "items": [request_row(row) for row in outcome.requests],
                    "sent_count": outcome.sent_count,
                }
        if submission is not None:
            submission.response_json = result
        return result


def _batch_row(batch: RequestBatch) -> dict[str, Any]:
    return {
        "id": batch.id,
        "status": batch.status,
        "version": batch.version,
        "items_total": batch.items_total,
        "employee_id": batch.employee_id,
        "group_chat_id": batch.group_chat_id,
    }


async def _load_batch(
    session: AsyncSession, principal: Staff, batch_id: int, *, lock: bool = False
) -> RequestBatch:
    stmt = select(RequestBatch).where(RequestBatch.id == batch_id)
    if principal.role != "owner":
        employee_id = await _employee_id_or_403(session, principal)
        stmt = stmt.where(RequestBatch.employee_id == employee_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    batch = await session.scalar(stmt.options(selectinload(RequestBatch.requests)))
    if batch is None:
        raise HTTPException(status_code=404, detail="Заявка-пакет не найдена")
    return batch


async def _batch_detail(session: AsyncSession, batch: RequestBatch) -> dict[str, Any]:
    rows = sorted(batch.requests, key=lambda row: (row.line_no or 0, row.id))
    stats = batch_request_service.compute_preview_stats(rows)
    items = [
        {
            **request_row(
                row, client_price=await published_client_price(session, row.id)
            ),
            "needs_review": bool(
                batch_request_service.compute_preview_stats([row]).needs_review
            ),
        }
        for row in rows
    ]
    return {
        "batch": _batch_row(batch),
        "items": items,
        "stats": {
            "recognized": stats.recognized,
            "needs_review": stats.needs_review,
            "duplicates": stats.duplicates,
        },
        "bot_text": render_template(
            "batch_preview",
            batch_id=batch.id,
            recognized=stats.recognized,
            needs_review=stats.needs_review,
            duplicates=stats.duplicates,
            items_block="\n".join(
                render_template(
                    "batch_preview_item",
                    line_no=row.line_no or index + 1,
                    source_text=row.source_text,
                    review_mark=" (?)" if item["needs_review"] else "",
                )
                for index, (row, item) in enumerate(zip(rows, items, strict=True))
            ),
        ),
    }


# Static batch routes must precede /{request_id}.
@router.get("/batches")
async def list_batches(
    principal: Staff,
    session: SessionDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    stmt = select(RequestBatch).where(
        RequestBatch.status.notin_(
            (RequestBatchStatus.closed.value, RequestBatchStatus.cancelled.value)
        )
    )
    if principal.role != "owner":
        stmt = stmt.where(
            RequestBatch.employee_id == await _employee_id_or_403(session, principal)
        )
    rows = list(
        await session.scalars(
            stmt.order_by(RequestBatch.id.desc()).limit(limit + 1).offset(offset)
        )
    )
    return {
        "items": [_batch_row(row) for row in rows[:limit]],
        "has_more": len(rows) > limit,
        "limit": limit,
        "offset": offset,
    }


@router.get("/batches/{batch_id}")
async def batch_detail(
    batch_id: int, principal: Staff, session: SessionDep
) -> dict[str, Any]:
    return await _batch_detail(session, await _load_batch(session, principal, batch_id))


@router.post("/batches/{batch_id}/items/{request_id}")
async def edit_batch_item_route(
    batch_id: int,
    request_id: int,
    payload: BatchItemIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    async with _atomic(session):
        batch = await _load_batch(session, principal, batch_id, lock=True)
        with service_errors(request_id=request_id):
            try:
                await batch_request_service.edit_draft_batch_item(
                    session,
                    batch=batch,
                    request_id=request_id,
                    expected_version=payload.version,
                    source_text=payload.source_text,
                )
            except batch_request_service.BatchItemNotFoundError as exc:
                raise _not_found(request_id) from exc
            except batch_request_service.InvalidBatchItemSourceError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Flush expires the server-generated updated_at used by the preview.
        await session.refresh(next(row for row in batch.requests if row.id == request_id))
        return await _batch_detail(session, batch)


@router.post("/batches/{batch_id}/confirm")
async def confirm_batch_route(
    batch_id: int,
    payload: BatchVersionIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    async with _atomic(session):
        batch = await _load_batch(session, principal, batch_id, lock=True)
        with service_errors():
            await batch_request_service.confirm_batch(
                session,
                batch=batch,
                expected_version=payload.version,
                telegram=telegram,
            )
        for row in batch.requests:
            await session.refresh(row)
        result = await _batch_detail(session, batch)
        result["bot_text"] = render_template(
            "batch_status_card",
            batch_id=batch.id,
            items_total=batch.items_total,
            known_today=sum(
                row.price_state == RequestPriceState.published for row in batch.requests
            ),
            awaiting=sum(
                row.price_state == RequestPriceState.collecting
                for row in batch.requests
            ),
            unresolved=sum(
                row.price_state == RequestPriceState.unresolved
                for row in batch.requests
            ),
            ready=0,
            no_price=0,
        )
        return result


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch_route(
    batch_id: int,
    payload: BatchVersionIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    async with _atomic(session):
        batch = await _load_batch(session, principal, batch_id, lock=True)
        with service_errors():
            await batch_request_service.cancel_batch(
                session, batch=batch, expected_version=payload.version
            )
        return {
            "batch": _batch_row(batch),
            "bot_text": f"Заявка-пакет #{batch.id} отменена.",
        }


@router.get("/{request_id}")
async def request_detail(
    request_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    request = await load_request_for_principal(session, principal, request_id)
    if request is None:
        raise _not_found(request_id)
    # Инстанс мог прийти из identity map с истёкшим updated_at (серверный onupdate):
    # без перечитывания ниже любой await с автофлашем ломает сериализацию.
    await session.refresh(request)
    deal = await deal_for_request(session, request_id)
    selection = await session.scalar(
        select(RequestPriceSelection)
        .where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == "published",
        )
        .order_by(RequestPriceSelection.selection_version.desc())
        .limit(1)
    )
    supplier_id = selection.selected_supplier_id if selection is not None else None
    supplier = await session.get(Supplier, supplier_id) if supplier_id else None
    return {
        "request": request_row(
            request, client_price=await published_client_price(session, request_id)
        ),
        "card": await render_request_card(session, request),
        "quotes": [quote_row(row) for row in await request_quotes(session, request_id)],
        "deal": deal_row(deal) if deal is not None else None,
        "purchase_context": {
            "supplier_id": supplier_id,
            "supplier_name": supplier.name if supplier is not None else None,
            "purchase_unit_price": (
                str(selection.purchase_unit_price)
                if selection is not None and selection.purchase_unit_price is not None
                else None
            ),
            "purchased_qty": request.requested_qty or 1,
        },
        "actions": _actions(request),
    }


@router.post("/{request_id}/setprice")
async def set_price(
    request_id: int,
    payload: SetPriceIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    price = payload.amount()
    async with _atomic(session):
        request = await _locked_request(session, principal, request_id)
        if request.status in _TERMINAL:
            raise HTTPException(
                status_code=409,
                detail=render_template("request_not_open", request_id=request_id),
            )
        supplier_id = payload.supplier_id or await resolve_manual_price_supplier(
            session, request_id=request_id
        )
        if supplier_id is None:
            raise HTTPException(
                status_code=409,
                detail=render_template("employee_price_prompt", request_id=request_id),
            )
        supplier = await session.get(Supplier, supplier_id)
        if supplier is None or not supplier.active:
            raise HTTPException(
                status_code=404,
                detail=render_template("supplier_not_found", supplier_id=supplier_id),
            )
        quote = await upsert_quote(
            session,
            request_id,
            supplier_id,
            price=price,
            qty=payload.qty,
            source=QuoteSource.manual,
            confidence=1.0,
        )
        return {
            "bot_text": render_template(
                "setprice_ok",
                request_id=request_id,
                supplier_name=supplier.name,
                supplier_id=supplier_id,
                price=price,
            ),
            "quote": quote_row(quote) if quote is not None else None,
        }


@router.post("/{request_id}/deal")
async def close_deal(
    request_id: int,
    payload: DealIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    async with _atomic(session):
        with service_errors(request_id=request_id, supplier_id=payload.supplier_id):
            request = await _locked_request(session, principal, request_id)
            selection = await session.scalar(
                select(RequestPriceSelection)
                .where(
                    RequestPriceSelection.request_id == request_id,
                    RequestPriceSelection.status == "published",
                )
                .order_by(RequestPriceSelection.selection_version.desc())
                .limit(1)
            )
            supplier_id = payload.supplier_id
            if supplier_id is None:
                if selection is None:
                    raise DealNoPriceSourceError(request_id)
                supplier_id = selection.selected_supplier_id
            price = payload.amount()
            if price is None:
                raise HTTPException(
                    status_code=409,
                    detail=render_template(
                        "employee_price_prompt", request_id=request_id
                    ),
                )
            client_price = payload.client_amount()
            if client_price is None and selection is not None:
                client_price = selection.client_unit_price
            deal = await confirm_purchase_for_request(
                session,
                request=request,
                supplier_id=supplier_id,
                purchase_unit_price=price,
                employee_id=request.employee_id,
                actor_telegram_id=principal.tg_id,
                purchased_qty=payload.purchased_qty,
                client_unit_price=client_price,
                override_reason=payload.override_reason,
                selection_id=selection.id if selection is not None else None,
                source_quote_id=(
                    selection.selected_quote_id
                    if selection is not None
                    and selection.selected_supplier_id == supplier_id
                    else None
                ),
            )
        return {
            "bot_text": render_template(
                "deal_closed",
                request_id=request_id,
                supplier_name=None,
                supplier_id=deal.chosen_supplier_id,
                final_price=deal.final_price,
            ),
            "deal": {
                **deal_row(deal),
                "selection_id": deal.selection_id,
                "source_quote_id": deal.source_quote_id,
                "override_reason": deal.override_reason,
                "recorded_by_employee_id": deal.recorded_by_employee_id,
            },
        }


@router.post("/{request_id}/cancel")
async def cancel(
    request_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    async with _atomic(session):
        with service_errors(request_id=request_id):
            request = await _locked_request(session, principal, request_id)
            await cancel_request(session, request_id=request_id)
            text = render_template("cancel_ok", request_id=request_id)
            await session.execute(
                insert(TelegramOutbox)
                .values(
                    dedupe_key=f"miniapp:cancel:{request_id}",
                    request_id=request_id,
                    chat_id=request.group_chat_id,
                    kind="request_cancelled",
                    text=text,
                    status="pending",
                )
                .on_conflict_do_nothing(index_elements=["dedupe_key"])
            )
        return {"bot_text": text}


@router.post("/{request_id}/recheck", dependencies=[Depends(require_rfq)])
async def recheck(
    request_id: int,
    payload: RecheckIn,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    hours = payload.hours if payload.hours is not None else RECHECK_HOURS_DEFAULT
    with service_errors(request_id=request_id):
        request = await load_request_for_principal(session, principal, request_id)
        if request is None:
            raise _not_found(request_id)
        updated = await schedule_recheck(session, request_id=request_id, hours=hours)
    await commit_or_flush(session)
    await session.refresh(updated)
    due_at = updated.recheck_at.isoformat() if updated.recheck_at else "—"
    return {
        "bot_text": render_template(
            "recheck_scheduled", request_id=request_id, hours=hours, due_at=due_at
        ),
        "request": request_row(updated),
    }


@router.post("/{request_id}/bargain", dependencies=[Depends(require_rfq)])
async def bargain(
    request_id: int,
    payload: BargainIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Торг: текст поставщику формируется только шаблонами внутри bargain_service."""
    from app.services.bargain_service import start_bargain

    price = payload.amount()
    with service_errors(request_id=request_id):
        request = await load_request_for_principal(session, principal, request_id)
        if request is None:
            raise _not_found(request_id)
        supplier_id = payload.supplier_id or await resolve_manual_price_supplier(
            session, request_id=request_id
        )
        await start_bargain(
            session,
            request_id=request_id,
            target_price=price,
            telegram=telegram,
            supplier_id=supplier_id,
        )
    await commit_or_flush(session)
    return {
        "bot_text": render_template(
            "bargain_sent",
            request_id=request_id,
            target_price=price,
            supplier_name=None,
            supplier_id=supplier_id,
        )
    }


@router.post("/{request_id}/lookup")
async def lookup(
    request_id: int,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Поиск цены в утверждённом прайсе — тот же путь, что у кнопки карточки бота."""
    from app.parsers.canonical_sku import price_list_sku_key_from_normalized
    from app.services.first_price_publication_service import (
        publish_price_list_price_safe,
    )
    from app.services.parser_diagnostics import record_lookup_misses
    from app.services.price_service import lookup_approved_price_list

    async with _atomic(session):
        request = await _locked_request(session, principal, request_id)
        if request.status in _TERMINAL:
            raise HTTPException(
                status_code=409,
                detail=render_template(
                    "request_not_open",
                    request_id=request_id,
                ),
            )
        if await publish_price_list_price_safe(session, request):
            return {
                "bot_text": render_template("price_lookup_done", request_id=request_id)
            }
        if request.price_state == RequestPriceState.published:
            return {
                "bot_text": render_template("price_lookup_done", request_id=request_id)
            }
        result = await lookup_approved_price_list(
            session,
            canonical_sku_key=request.canonical_sku_key or "",
            price_list_sku_key=price_list_sku_key_from_normalized(request.normalized_json),
        )
        if result.reason is None:
            return {
                "bot_text": render_template("price_lookup_done", request_id=request_id)
            }
        request.price_state = RequestPriceState.unresolved
        await record_lookup_misses(session, telegram, [(request, result.reason)])
        return {
            "bot_text": render_template(
                "price_lookup_again",
                request_id=request_id,
                reason_text=result.reason.plain(),
            )
        }


@router.post("/{request_id}/parser")
async def check_parser(
    request_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    from app.services.first_price_publication_service import publish_parser_price_safe

    async with _atomic(session):
        request = await _locked_request(session, principal, request_id)
        if request.status in _TERMINAL:
            raise HTTPException(
                status_code=409,
                detail=render_template("request_not_open", request_id=request_id),
            )
        outcome, cheaper_note = await publish_parser_price_safe(session, request)
        if outcome == "sent":
            text = "Цена из парсера поставлена в очередь отправки клиенту."
        else:
            template = "parser_price_already" if outcome == "already" else "parser_price_missing"
            text = render_template(template, request_id=request_id)
        if cheaper_note:
            text = f"{text}\n{cheaper_note}"
            await _ActorReplies(session, principal.tg_id, request_id).send_message(
                principal.tg_id, cheaper_note
            )
        return {"outcome": outcome, "bot_text": text}


@router.post("/{request_id}/cheaper")
async def cheaper(
    request_id: int,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Owners act as owners; all internal feedback goes to the actual actor."""
    from app.services.channel_sku_price_service import publish_cheaper_channel_price

    async with _atomic(session):
        await _locked_request(session, principal, request_id)
        replies = _ActorReplies(session, principal.tg_id, request_id)
        # Этот путь зовёт только send_message: остальной протокол здесь не нужен.
        result = await publish_cheaper_channel_price(
            session,
            telegram=typing_cast(TelegramClientProtocol, replies),
            request_id=request_id,
            actor_employee_id=principal.employee_id
            if principal.role == "employee"
            else None,
            actor_telegram_id=principal.tg_id,
        )
        if result == "published":
            text = render_template(
                "cheaper_published_staff",
                request_id=request_id,
                price=await published_client_price(session, request_id),
            )
        else:
            template = {
                "no_price": "cheaper_no_price",
                "stale": "cheaper_stale",
                "no_better": "cheaper_no_better",
                "already": "cheaper_already",
                "closed": "cheaper_closed",
                "not_found": "cheaper_not_found",
                "below_purchase": "cheaper_below_purchase",
            }[result]
            text = render_template(template, request_id=request_id)
        await replies.send_message(principal.tg_id, text)
        return {"outcome": result, "bot_text": text}


class _ActorReplies:
    """Collapse internal feedback to the actor's private outbox, never the client chat."""

    def __init__(self, session: AsyncSession, actor_id: int, request_id: int) -> None:
        self.session = session
        self.actor_id = actor_id
        self.request_id = request_id
        self.operation = uuid4().hex
        self.seen: set[str] = set()

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int:
        if text not in self.seen:
            self.seen.add(text)
            self.session.add(
                TelegramOutbox(
                    dedupe_key=f"miniapp:cheaper:staff:{self.operation}:{len(self.seen)}",
                    request_id=self.request_id,
                    chat_id=self.actor_id,
                    kind="staff_notice",
                    text=text,
                    status="pending",
                    reply_markup=kwargs.get("reply_markup"),
                    parse_mode=kwargs.get("parse_mode"),
                )
            )
        return 0
