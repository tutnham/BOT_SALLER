"""Неразобранные ответы поставщиков — только в режиме рассылки (RFQ)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db.models import Employee, Request, SupplierMessageItem
from app.db.unit_of_work import caller_owns_transaction, commit_or_flush
from app.miniapp import labels
from app.miniapp.deps import SessionDep, Staff, TelegramDep
from app.miniapp.principal import log_action, require_rfq
from app.miniapp.schemas import BindIn
from app.miniapp.serialize import money, stamp
from app.services import supplier_review_service
from app.templates.messages_ru import render_template

router = APIRouter()


def _item_row(item: SupplierMessageItem) -> dict[str, Any]:
    supplier = item.message_in.supplier if item.message_in is not None else None
    return {
        "id": item.id,
        "message_in_id": item.message_in_id,
        "line_no": item.line_no,
        "raw_text": item.raw_text,
        "parsed_price": money(item.parsed_price),
        "parse_method": item.parse_method,
        "bind_status": item.bind_status,
        "request_id": item.request_id,
        "confidence": item.confidence,
        "conflict_reason": item.conflict_reason,
        "supplier_id": supplier.id if supplier is not None else None,
        "supplier_name": supplier.name if supplier is not None else None,
        "candidate_request_ids": [
            int(cid)
            for cid in ((item.parsed_json or {}).get("candidate_request_ids") or [])
        ],
        "created_at": stamp(item.created_at),
    }


@router.get("/pending-items", dependencies=[Depends(require_rfq)])
async def pending_items(
    principal: Staff,
    session: SessionDep,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    if principal.role == "owner":
        items = await supplier_review_service.list_all_pending_items(
            session, limit=limit + 1, offset=offset
        )
    else:
        if principal.employee_id is None:
            raise HTTPException(
                status_code=403, detail=labels.UI_TEXTS["staff_action_required"]
            )
        employee = await session.get(Employee, int(principal.employee_id))
        if employee is None:
            raise HTTPException(status_code=403, detail=labels.UI_TEXTS["staff_action_required"])
        items = await supplier_review_service.list_pending_items_for_employee(
            session, employee=employee, limit=limit + 1, offset=offset
        )
    return {"items": [_item_row(item) for item in items[:limit]], "has_more": len(items) > limit}


@router.post("/pending-items/{item_id}/bind", dependencies=[Depends(require_rfq)])
async def bind_item(
    item_id: int,
    payload: BindIn,
    principal: Staff,
    session: SessionDep,
    telegram: TelegramDep,
) -> dict[str, Any]:
    """Привязка ответа к заявке: тот же manual_bind_message, что в инбоксе бота."""
    from app.application.manual_bind import manual_bind_message
    from app.services.jev_decision_store import record_employee_review

    item = await supplier_review_service.lock_pending_item(session, item_id)
    if item is None:
        raise HTTPException(status_code=409, detail=labels.UI_TEXTS["item_gone"])
    employee = (
        await session.get(Employee, int(principal.employee_id))
        if principal.employee_id is not None
        else None
    )
    if principal.role != "owner":
        allowed = employee is not None and await supplier_review_service.employee_can_resolve_item(
            session, employee=employee, item=item, request_id=payload.request_id
        )
        if not allowed:
            raise HTTPException(
                status_code=403, detail=render_template("bind_failed", reason="нет доступа")
            )
    request = await session.get(Request, payload.request_id)
    if item.message_in is None or request is None:
        raise HTTPException(status_code=404, detail=labels.UI_TEXTS["not_found"])
    token = caller_owns_transaction.set(True)
    try:
        async with session.begin_nested():
            outcome = await manual_bind_message(
                session,
                message_in_id=int(item.message_in_id),
                request_id=payload.request_id,
                telegram=telegram,
            )
            if outcome not in {"ok", "already_bound"}:
                raise HTTPException(
                    status_code=409,
                    detail=render_template("bind_failed", reason="заявка недоступна для привязки"),
                )
            await supplier_review_service.resolve_item(
                session, item, request_id=payload.request_id, bind_method=principal.role
            )
            await record_employee_review(
                session,
                message_in_id=int(item.message_in_id),
                outcome="bound",
                employee_id=employee.id if employee is not None else None,
            )
    finally:
        caller_owns_transaction.reset(token)
    await commit_or_flush(session)
    log_action(principal, f"bind item_id={item_id} request_id={payload.request_id}")
    return {"bot_text": render_template("bind_ok", request_id=payload.request_id)}


@router.post("/pending-items/{item_id}/ignore", dependencies=[Depends(require_rfq)])
async def ignore_item(
    item_id: int,
    principal: Staff,
    session: SessionDep,
) -> dict[str, Any]:
    from app.services.jev_decision_store import record_employee_review

    item = await supplier_review_service.lock_pending_item(session, item_id)
    if item is None:
        raise HTTPException(status_code=409, detail=labels.UI_TEXTS["item_gone"])
    if principal.role != "owner" and (
        principal.employee_id is None
        or not await supplier_review_service.employee_can_view_item(
            session, employee_id=principal.employee_id, item_id=item.id
        )
    ):
        raise HTTPException(status_code=403, detail=labels.UI_TEXTS["access_denied"])
    await supplier_review_service.resolve_item(
        session, item, request_id=None, bind_method="ignored"
    )
    await record_employee_review(
        session,
        message_in_id=int(item.message_in_id),
        outcome="ignored",
        employee_id=principal.employee_id,
    )
    await commit_or_flush(session)
    log_action(principal, f"ignore item_id={item_id}")
    return {"bot_text": render_template("bind_ignored_ok")}
