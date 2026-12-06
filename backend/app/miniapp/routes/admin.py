"""Экраны владельца: сотрудники, поставщики, наценки, новые чаты, Business."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.db.models import ClientGroup, ClientGroupAssignment, Employee
from app.db.unit_of_work import commit_or_flush
from app.miniapp import labels
from app.miniapp.deps import Owner, SessionDep, Staff
from app.miniapp.errors import service_errors
from app.miniapp.principal import log_action, require_rfq
from app.miniapp.readmodel import employee_group_chat_ids, pending_chats
from app.miniapp.schemas import BindSupplierIn, EmployeeIn, MarkupIn, SupplierIn
from app.miniapp.serialize import day, stamp
from app.services import admin_service, markup_service

router = APIRouter()


@router.get("/groups")
async def groups(principal: Staff, session: SessionDep) -> dict[str, Any]:
    rows = [row for row in await admin_service.list_client_groups(session) if row.active]
    if principal.role != "owner":
        employee_id = principal.employee_id
        allowed = await employee_group_chat_ids(session, employee_id) if employee_id else set()
        rows = [row for row in rows if row.chat_id in allowed]
    return {
        "items": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "title": row.title or str(row.chat_id),
                "active": row.active,
            }
            for row in rows
        ]
    }


@router.get("/employees")
async def employees(_: Owner, session: SessionDep) -> dict[str, Any]:
    return {
        "items": [
            {
                "id": row.id,
                "name": row.name,
                "telegram_id": row.telegram_id,
                "active": row.active,
                "created_at": stamp(row.created_at),
            }
            for row in await admin_service.list_employees(session)
        ]
    }


@router.post("/employees")
async def add_employee(payload: EmployeeIn, principal: Owner, session: SessionDep) -> dict[str, Any]:
    with service_errors():
        employee = await admin_service.add_employee(
            session, name=payload.name, telegram_id=payload.telegram_id
        )
    await commit_or_flush(session)
    log_action(principal, f"add_employee id={employee.id}")
    return {"id": employee.id, "bot_text": labels.UI_TEXTS["saved"]}


@router.post("/employees/{employee_id}/toggle")
async def toggle_employee(
    employee_id: int, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    with service_errors():
        employee = await admin_service.toggle_employee_active(
            session, employee_id, actor_telegram_id=principal.tg_id
        )
    await commit_or_flush(session)
    return {"id": employee.id, "active": employee.active}


@router.delete("/employees/{employee_id}")
async def delete_employee(employee_id: int, principal: Owner, session: SessionDep) -> dict[str, Any]:
    with service_errors():
        employee = await admin_service.delete_employee(session, employee_id)
    await commit_or_flush(session)
    log_action(principal, f"delete_employee id={employee_id}")
    return {"id": employee.id, "bot_text": labels.UI_TEXTS["saved"]}


class EmployeeGroupsIn(BaseModel):
    chat_ids: list[int] = Field(max_length=1000)


@router.get("/employees/{employee_id}/groups")
async def employee_groups(employee_id: int, _: Owner, session: SessionDep) -> dict[str, Any]:
    if await session.get(Employee, employee_id) is None:
        raise HTTPException(status_code=404, detail="Сотрудник не найден.")
    assigned = await employee_group_chat_ids(session, employee_id)
    return {"items": [
        {"chat_id": group.chat_id, "title": group.title or str(group.chat_id),
         "active": group.active, "assigned": group.chat_id in assigned}
        for group in await admin_service.list_client_groups(session)
    ]}


@router.put("/employees/{employee_id}/groups")
async def set_employee_groups(
    employee_id: int, payload: EmployeeGroupsIn, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    from app.services.audit_service import record_admin_mutation

    employee = await session.scalar(select(Employee).where(Employee.id == employee_id).with_for_update())
    if employee is None:
        raise HTTPException(status_code=404, detail="Сотрудник не найден.")
    selected = set(payload.chat_ids)
    rows = list(await session.scalars(select(ClientGroup).where(ClientGroup.chat_id.in_(selected))))
    if {group.chat_id for group in rows} != selected:
        raise HTTPException(status_code=422, detail="Выберите зарегистрированные клиентские группы.")
    previous = await employee_group_chat_ids(session, employee_id)
    await session.execute(delete(ClientGroupAssignment).where(ClientGroupAssignment.employee_id == employee_id))
    session.add_all([
        ClientGroupAssignment(employee_id=employee_id, client_group_id=group.id)
        for group in rows
    ])
    await record_admin_mutation(
        session, action="miniapp_employee_groups", entity_type="employee",
        entity_id=str(employee_id), actor_telegram_id=principal.tg_id,
        previous_state={"chat_ids": sorted(previous)}, new_state={"chat_ids": sorted(selected)},
    )
    await commit_or_flush(session)
    return {"chat_ids": sorted(selected), "bot_text": labels.UI_TEXTS["saved"]}


@router.get("/suppliers")
async def suppliers(principal: Staff, session: SessionDep) -> dict[str, Any]:
    if principal.role != "owner":
        return {"items": [
            {"id": row.id, "name": row.name, "active": row.active}
            for row in await admin_service.list_suppliers(session) if row.active
        ]}
    return {
        "items": [
            {
                "id": row.id,
                "name": row.name,
                "telegram_id": row.telegram_id,
                "active": row.active,
                "rfq_enabled": row.rfq_enabled,
                "dm_ok": row.dm_ok,
                "price_channel_username": row.price_channel_username,
                "last_price_sync_at": stamp(row.last_price_sync_at),
            }
            for row in await admin_service.list_suppliers(session)
        ]
    }


@router.post("/suppliers")
async def add_supplier(payload: SupplierIn, principal: Owner, session: SessionDep) -> dict[str, Any]:
    with service_errors():
        supplier = await admin_service.add_supplier(
            session,
            name=payload.name,
            telegram_id=payload.telegram_id,
            bound_by_owner_id=principal.owner_id,
        )
    await commit_or_flush(session)
    log_action(principal, f"add_supplier id={supplier.id}")
    return {"id": supplier.id, "bot_text": labels.UI_TEXTS["saved"]}


@router.post("/suppliers/{supplier_id}/toggle")
async def toggle_supplier(supplier_id: int, _: Owner, session: SessionDep) -> dict[str, Any]:
    with service_errors(supplier_id=supplier_id):
        supplier = await admin_service.toggle_supplier_active(session, supplier_id)
    await commit_or_flush(session)
    return {"id": supplier.id, "active": supplier.active}


@router.get("/markups")
async def markups(_: Owner, session: SessionDep) -> dict[str, Any]:
    rules = await markup_service.list_active_rules(session)
    return {
        "items": [
            {
                "id": rule.id,
                "label": markup_service.markup_rule_label(rule),
                "category": rule.category,
                "markup_rub": None if rule.markup_fixed is None else str(rule.markup_fixed),
                "priority": rule.priority,
                "updated_at": stamp(rule.updated_at),
            }
            for rule in rules
        ]
    }


@router.post("/markups/{rule_id}")
async def set_markup(
    rule_id: int, payload: MarkupIn, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    with service_errors():
        rule = await markup_service.update_rule_markup_by_id(
            session, rule_id, payload.amount()
        )
    if rule is None:
        raise HTTPException(status_code=404, detail=labels.UI_TEXTS["not_found"])
    await commit_or_flush(session)
    log_action(principal, f"markup rule_id={rule_id}")
    return {"id": rule.id, "markup_rub": str(rule.markup_fixed), "bot_text": labels.UI_TEXTS["saved"]}


@router.get("/pending-chats")
async def new_chats(_: Owner, session: SessionDep) -> dict[str, Any]:
    return {
        "items": [
            {
                "chat_id": row.chat_id,
                "chat_type": row.chat_type.value,
                "title": row.title,
                "invited_by_tg_id": row.invited_by_tg_id,
                "created_at": stamp(row.created_at),
                "labels": {
                    "supplier": labels.BOT_LABELS["bind_supplier"],
                    "client": labels.BOT_LABELS["bind_client"],
                    "ignore": labels.BOT_LABELS["ignore"],
                },
            }
            for row in await pending_chats(session)
        ]
    }


@router.post("/pending-chats/{chat_id}/supplier", dependencies=[Depends(require_rfq)])
async def bind_chat_supplier(
    chat_id: int, payload: BindSupplierIn, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    with service_errors(supplier_id=payload.supplier_id):
        await admin_service.bind_pending_chat_as_supplier(
            session,
            chat_id=chat_id,
            supplier_id=payload.supplier_id,
            bound_by_owner_id=principal.owner_id or 0,
        )
    await commit_or_flush(session)
    log_action(principal, f"bind_chat_supplier chat_id={chat_id}")
    return {"bot_text": labels.UI_TEXTS["saved"]}


@router.post("/pending-chats/{chat_id}/client-group")
async def bind_chat_client_group(
    chat_id: int, principal: Owner, session: SessionDep
) -> dict[str, Any]:
    with service_errors():
        await admin_service.bind_pending_chat_as_client_group(
            session,
            chat_id=chat_id,
            title=None,
            bound_by_owner_id=principal.owner_id or 0,
        )
    await commit_or_flush(session)
    log_action(principal, f"bind_chat_client_group chat_id={chat_id}")
    return {"bot_text": labels.UI_TEXTS["saved"]}


@router.delete("/pending-chats/{chat_id}")
async def ignore_chat(chat_id: int, principal: Owner, session: SessionDep) -> dict[str, Any]:
    with service_errors():
        await admin_service.delete_pending_chat(session, chat_id)
    await commit_or_flush(session)
    log_action(principal, f"ignore_chat chat_id={chat_id}")
    return {"bot_text": labels.UI_TEXTS["saved"]}


@router.get("/business", dependencies=[Depends(require_rfq)])
async def business_connections(_: Owner, session: SessionDep) -> dict[str, Any]:
    return {
        "items": [
            {
                "tg_user_id": row.tg_user_id,
                "business_connection_id": row.business_connection_id,
                "can_reply": row.can_reply,
                "can_read_messages": row.can_read_messages,
                "is_enabled": row.is_enabled,
                "created_at": day(row.created_at.date())
                if getattr(row, "created_at", None) is not None
                else None,
            }
            for row in await admin_service.list_business_connections(session)
        ]
    }
