"""Заявки: список, карточка, создание и действия — всё через существующие сервисы."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    QuoteSource,
    Request,
    RequestPriceState,
    RequestStatus,
    Supplier,
)
from app.db.unit_of_work import commit_or_flush
from app.miniapp import labels
from app.miniapp.config_gate import feature_flags
from app.miniapp.deps import SessionDep, Staff, TelegramDep, load_request_for_principal
from app.miniapp.errors import service_errors
from app.miniapp.principal import require_rfq
from app.miniapp.readmodel import (
    deal_for_request,
    published_client_price,
    request_quotes,
)
from app.miniapp.schemas import (
    BargainIn,
    DealIn,
    RecheckIn,
    RequestCreateIn,
    SetPriceIn,
)
from app.miniapp.serialize import deal_row, quote_row, request_row
from app.services import admin_service, batch_request_service
from app.services.deal_service import (
    cancel_request,
    create_deal,
    create_deal_from_selection,
)
from app.services.price_actor_service import resolve_manual_price_supplier
from app.services.quote_service import upsert_quote
from app.services.recheck_service import RECHECK_HOURS_DEFAULT, schedule_recheck
from app.services.request_card_service import render_request_card
from app.services.request_service import create_request, list_open_requests_for_employee
from app.templates.messages_ru import render_template

router = APIRouter(prefix="/requests")

_TERMINAL = (RequestStatus.closed, RequestStatus.cancelled)


def _not_found(request_id: int) -> HTTPException:
    return HTTPException(
        status_code=404, detail=render_template("request_not_found", request_id=request_id)
    )


def _denied_action() -> HTTPException:
    return HTTPException(status_code=403, detail=labels.UI_TEXTS["staff_action_required"])


def _actions(request: Request) -> list[dict[str, str]]:
    """Те же кнопки, что в карточке бота, и тот же гейт по статусу и флагу RFQ."""
    if request.status in _TERMINAL:
        return []
    deal_button = {"key": "deal", "label": labels.BOT_LABELS["deal"]}
    cancel_button = {"key": "cancel", "label": labels.BOT_LABELS["cancel"]}
    if feature_flags()["supplier_rfq_enabled"]:
        return [
            {"key": "cheaper", "label": labels.BOT_LABELS["cheaper"]},
            {"key": "bargain", "label": labels.BOT_LABELS["bargain"]},
            {"key": "recheck", "label": labels.BOT_LABELS["recheck"]},
            deal_button,
            cancel_button,
        ]
    items: list[dict[str, str]] = []
    if request.price_state != RequestPriceState.published.value:
        items.append({"key": "lookup", "label": labels.BOT_LABELS["lookup"]})
    items.extend([deal_button, cancel_button])
    return items


async def _employee_id_or_403(principal: Staff, fallback: int | None = None) -> int:
    employee_id = fallback if fallback is not None else principal.employee_id
    if employee_id is None:
        raise _denied_action()
    return int(employee_id)


@router.get("")
async def list_requests(
    principal: Staff,
    session: SessionDep,
    scope: str = Query(default="own", pattern="^(own|all)$"),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    if principal.role == "owner" and scope == "all":
        rows = [
            row for row in await admin_service.list_requests(session) if row.status not in _TERMINAL
        ]
    else:
        employee_id = await _employee_id_or_403(principal)
        rows = await list_open_requests_for_employee(
            session, employee_id=employee_id, limit=limit
        )
    items = [
        request_row(
            row, client_price=await published_client_price(session, int(row.id))
        )
        for row in rows
    ]
    return {"items": items, "scope": scope if principal.role == "owner" else "own"}


@router.post("")
async def create_request_route(
    payload: RequestCreateIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    employee_id = await _employee_id_or_403(principal, payload.employee_id)
    group_chat_id = payload.group_chat_id or await _only_active_group(session)
    if group_chat_id is None:
        raise HTTPException(status_code=409, detail=labels.UI_TEXTS["group_required"])
    if batch_request_service.should_use_batch_flow(payload.source_text):
        batch = await batch_request_service.create_draft_batch(
            session,
            group_chat_id=group_chat_id,
            employee_id=employee_id,
            source_text=payload.source_text,
        )
        await commit_or_flush(session)
        return {"kind": "batch", "batch_id": batch.id, "version": batch.version}
    with service_errors():
        outcome = await create_request(
            session,
            group_chat_id=group_chat_id,
            employee_id=employee_id,
            source_text=payload.source_text,
            telegram=telegram,
        )
    return {
        "kind": "requests",
        "items": [request_row(row) for row in outcome.requests],
        "sent_count": outcome.sent_count,
    }


async def _only_active_group(session: AsyncSession) -> int | None:
    """Группа по умолчанию, только когда она одна активная: выбор без угадывания."""
    groups = [row for row in await admin_service.list_client_groups(session) if row.active]
    if len(groups) == 1:
        return int(groups[0].chat_id)
    return None


@router.get("/{request_id}")
async def request_detail(
    request_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    request = await load_request_for_principal(session, principal, request_id)
    if request is None:
        raise _not_found(request_id)
    deal = await deal_for_request(session, request_id)
    return {
        "request": request_row(
            request, client_price=await published_client_price(session, request_id)
        ),
        "card": await render_request_card(session, request),
        "quotes": [quote_row(row) for row in await request_quotes(session, request_id)],
        "deal": deal_row(deal) if deal is not None else None,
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
    request = await load_request_for_principal(session, principal, request_id)
    if request is None:
        raise _not_found(request_id)
    if request.status in _TERMINAL:
        raise HTTPException(
            status_code=409, detail=render_template("request_not_open", request_id=request_id)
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
    if supplier is None:
        raise HTTPException(
            status_code=404, detail=render_template("supplier_not_found", supplier_id=supplier_id)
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
    await commit_or_flush(session)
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
    price = payload.amount()
    with service_errors(request_id=request_id):
        request = await load_request_for_principal(session, principal, request_id)
        if request is None:
            raise _not_found(request_id)
        if payload.supplier_id is None:
            # Тот же путь, что у карточки бота без номера поставщика.
            if price is None:
                raise HTTPException(
                    status_code=409,
                    detail=render_template("employee_price_prompt", request_id=request_id),
                )
            deal = await create_deal_from_selection(
                session, request_id=request_id, final_price=price
            )
        elif price is None:
            raise HTTPException(
                status_code=409,
                detail=render_template("employee_price_prompt", request_id=request_id),
            )
        else:
            deal = await create_deal(
                session,
                request_id=request_id,
                supplier_id=payload.supplier_id,
                final_price=price,
            )
    await commit_or_flush(session)
    return {
        "bot_text": render_template(
            "deal_closed",
            request_id=request_id,
            supplier_name=None,
            supplier_id=deal.chosen_supplier_id or payload.supplier_id,
            final_price=deal.final_price,
        ),
        "deal": deal_row(deal),
    }


@router.post("/{request_id}/cancel")
async def cancel(
    request_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    with service_errors(request_id=request_id):
        request = await load_request_for_principal(session, principal, request_id)
        if request is None:
            raise _not_found(request_id)
        await cancel_request(session, request_id=request_id)
    await commit_or_flush(session)
    return {"bot_text": render_template("cancel_ok", request_id=request_id)}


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
    from app.services.first_price_publication_service import (
        publish_price_list_price_safe,
    )
    from app.services.parser_diagnostics import record_lookup_misses
    from app.services.price_service import lookup_approved_price_list

    request = await load_request_for_principal(session, principal, request_id)
    if request is None:
        raise _not_found(request_id)
    if await publish_price_list_price_safe(session, request):
        return {"bot_text": render_template("price_lookup_done", request_id=request_id)}
    if request.price_state == RequestPriceState.published:
        return {"bot_text": render_template("price_lookup_done", request_id=request_id)}
    result = await lookup_approved_price_list(
        session, canonical_sku_key=request.canonical_sku_key or ""
    )
    if result.reason is None:
        return {"bot_text": render_template("price_lookup_done", request_id=request_id)}
    await record_lookup_misses(session, telegram, [(request, result.reason)])
    return {
        "bot_text": render_template(
            "price_lookup_again",
            request_id=request_id,
            reason_text=result.reason.plain(),
        )
    }


@router.post("/{request_id}/cheaper")
async def cheaper(
    request_id: int,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Дешевле прайс-канала — вызов того же кода, что у команды /cheaper."""
    from app.handlers.employee_commands import _run_cheaper

    request = await load_request_for_principal(session, principal, request_id)
    if request is None:
        raise _not_found(request_id)
    employee_id = await _employee_id_or_403(principal)
    group_chat_id = int(request.group_chat_id)
    await _run_cheaper(
        session,
        chat_id=group_chat_id,
        source_chat_id=group_chat_id,
        employee_id=employee_id,
        is_private_chat=False,
        telegram_id=principal.tg_id,
        telegram=telegram,
        request_id=request_id,
    )
    return {"bot_text": labels.UI_TEXTS["saved"]}
