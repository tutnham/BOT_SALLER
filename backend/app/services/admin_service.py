"""Business operations for the owner admin menu.

All write-side logic lives here; admin_menu.py handles only Telegram UI.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdminDialog,
    BusinessConnection,
    ClientGroup,
    Deal,
    Employee,
    MessageIn,
    MessageOut,
    ParsedItem,
    PendingChat,
    PriceListDraft,
    ProductCategory,
    Quote,
    RawPrice,
    Request,
    Supplier,
    SupplierBindToken,
    SupplierCategory,
    SupplierChat,
    SupplierChatType,
)
from app.services.routing_service import chat_role
from app.utils.whitelist import get_employee_by_telegram_id

_DIALOG_TTL = timedelta(minutes=15)


def _now() -> datetime:
    return datetime.now(UTC)


class ChatConflictError(Exception):
    """Chat is already bound to a different role."""


class UnknownPendingChatError(Exception):
    """Pending chat not found."""


class SupplierNotFoundError(Exception):
    """Supplier id not found."""


class EmployeeNotFoundError(Exception):
    """Employee id not found."""


class DuplicateEmployeeTelegramIdError(Exception):
    """Employee with this telegram_id already exists."""


class EmployeeHasRequestsError(Exception):
    """Employee still owns requests and cannot be hard-deleted."""

    def __init__(self, employee_id: int, request_count: int) -> None:
        super().__init__(employee_id)
        self.employee_id = employee_id
        self.request_count = request_count


class PriceChannelBusyError(Exception):
    """Telegram price channel already bound to another supplier."""


ADMIN_LIST_LIMIT = 200


async def list_employees(session: AsyncSession) -> list[Employee]:
    result = await session.execute(
        select(Employee)
        .order_by(Employee.name.asc(), Employee.id.asc())
        .limit(ADMIN_LIST_LIMIT)
    )
    return list(result.scalars().all())


async def add_employee(
    session: AsyncSession,
    *,
    name: str,
    telegram_id: int,
) -> Employee:
    existing = await get_employee_by_telegram_id(
        session, telegram_id, require_active=False
    )
    if existing is not None:
        raise DuplicateEmployeeTelegramIdError(telegram_id)

    employee = Employee(name=name, telegram_id=telegram_id, active=True)
    session.add(employee)
    await session.flush()
    return employee


async def toggle_employee_active(
    session: AsyncSession,
    employee_id: int,
    *,
    actor_telegram_id: int | None = None,
) -> Employee:
    from app.services.audit_service import record_admin_mutation

    employee = await session.get(Employee, employee_id)
    if employee is None:
        raise EmployeeNotFoundError(employee_id)
    before = {"active": employee.active}
    employee.active = not employee.active
    await record_admin_mutation(
        session,
        action="employee_toggle_active",
        entity_type="employee",
        entity_id=str(employee_id),
        actor_telegram_id=actor_telegram_id,
        previous_state=before,
        new_state={"active": employee.active},
    )
    await session.flush()
    return employee


async def delete_employee(session: AsyncSession, employee_id: int) -> Employee:
    """Hard-delete an employee who has no requests."""
    employee = await session.get(Employee, employee_id)
    if employee is None:
        raise EmployeeNotFoundError(employee_id)

    count = int(
        (
            await session.execute(
                select(func.count(Request.id)).where(Request.employee_id == employee_id)
            )
        ).scalar_one()
    )
    if count:
        raise EmployeeHasRequestsError(employee_id, count)

    await session.execute(
        update(PriceListDraft)
        .where(PriceListDraft.approved_by == employee_id)
        .values(approved_by=None)
    )
    await session.delete(employee)
    await session.flush()
    return employee


async def delete_supplier(session: AsyncSession, supplier_id: int) -> Supplier:
    """Hard-delete a supplier and dependent rows; leave requests themselves."""
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)

    raw_ids = (
        await session.execute(
            select(RawPrice.id).where(RawPrice.supplier_id == supplier_id)
        )
    ).scalars().all()
    if raw_ids:
        await session.execute(
            delete(ParsedItem).where(ParsedItem.raw_price_id.in_(raw_ids))
        )
        await session.execute(delete(RawPrice).where(RawPrice.supplier_id == supplier_id))

    await session.execute(delete(Quote).where(Quote.supplier_id == supplier_id))
    await session.execute(delete(MessageIn).where(MessageIn.supplier_id == supplier_id))
    await session.execute(delete(MessageOut).where(MessageOut.supplier_id == supplier_id))
    await session.execute(
        update(Deal)
        .where(Deal.chosen_supplier_id == supplier_id)
        .values(chosen_supplier_id=None)
    )
    await session.execute(
        delete(SupplierChat).where(SupplierChat.supplier_id == supplier_id)
    )
    await session.execute(
        delete(SupplierBindToken).where(SupplierBindToken.supplier_id == supplier_id)
    )
    await session.delete(supplier)
    await session.flush()
    return supplier


async def list_suppliers(session: AsyncSession) -> list[Supplier]:
    result = await session.execute(
        select(Supplier)
        .order_by(Supplier.name.asc(), Supplier.id.asc())
        .limit(ADMIN_LIST_LIMIT)
    )
    return list(result.scalars().all())


async def list_supplier_chats(
    session: AsyncSession,
    supplier_id: int,
) -> list[SupplierChat]:
    result = await session.execute(
        select(SupplierChat)
        .where(SupplierChat.supplier_id == supplier_id)
        .order_by(SupplierChat.is_default.desc(), SupplierChat.created_at.desc())
    )
    return list(result.scalars().all())


async def _ensure_private_supplier_chat(
    session: AsyncSession,
    supplier: Supplier,
    telegram_id: int,
    bound_by_owner_id: int | None,
) -> None:
    """Create or reactivate a private SupplierChat for the given telegram_id."""
    chats = await list_supplier_chats(session, supplier.id)
    has_default = any(c.is_default and c.active for c in chats)

    existing = next(
        (c for c in chats if c.chat_id == telegram_id and c.chat_type == SupplierChatType.private),
        None,
    )
    if existing is not None:
        existing.active = True
        existing.is_default = True
    else:
        session.add(
            SupplierChat(
                supplier_id=supplier.id,
                chat_id=telegram_id,
                chat_type=SupplierChatType.private,
                is_default=not has_default,
                active=True,
                bound_by_owner_id=bound_by_owner_id,
            )
        )
        await session.flush()

    refreshed = await list_supplier_chats(session, supplier.id)
    for c in refreshed:
        if c.chat_id != telegram_id and c.is_default:
            c.is_default = False


async def add_supplier(
    session: AsyncSession,
    *,
    name: str,
    telegram_id: int | None = None,
    bound_by_owner_id: int | None = None,
) -> Supplier:
    supplier = Supplier(name=name, telegram_id=telegram_id, active=True, rfq_enabled=True)
    session.add(supplier)
    await session.flush()
    for category in ProductCategory:
        session.add(
            SupplierCategory(supplier_id=supplier.id, category=category.value)
        )
    await session.flush()
    if telegram_id is not None:
        await _ensure_private_supplier_chat(
            session, supplier, telegram_id, bound_by_owner_id
        )
    return supplier


async def rename_supplier(
    session: AsyncSession,
    supplier_id: int,
    name: str,
) -> Supplier:
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)
    supplier.name = name
    await session.flush()
    return supplier


async def toggle_supplier_active(
    session: AsyncSession,
    supplier_id: int,
) -> Supplier:
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)
    supplier.active = not supplier.active
    await session.flush()
    return supplier


async def list_supplier_categories(session: AsyncSession, supplier_id: int) -> set[str]:
    result = await session.execute(
        select(SupplierCategory.category).where(SupplierCategory.supplier_id == supplier_id)
    )
    return set(result.scalars().all())


async def toggle_supplier_category(
    session: AsyncSession,
    supplier_id: int,
    category: str,
) -> set[str]:
    """Turn one product category on or off for RFQ routing."""
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)
    allowed = {item.value for item in ProductCategory}
    if category not in allowed:
        raise ValueError(f"unknown category: {category}")
    existing = await session.scalar(
        select(SupplierCategory).where(
            SupplierCategory.supplier_id == supplier_id,
            SupplierCategory.category == category,
        )
    )
    if existing is None:
        session.add(SupplierCategory(supplier_id=supplier_id, category=category))
    else:
        await session.delete(existing)
    await session.flush()
    return await list_supplier_categories(session, supplier_id)


async def set_supplier_default_chat(
    session: AsyncSession,
    supplier_id: int,
    chat_id: int,
) -> SupplierChat:
    result = await session.execute(
        select(SupplierChat).where(
            SupplierChat.supplier_id == supplier_id,
            SupplierChat.chat_id == chat_id,
            SupplierChat.chat_type != SupplierChatType.business_dm,
        )
    )
    chat = result.scalar_one_or_none()
    if chat is None:
        raise SupplierNotFoundError(supplier_id)

    # Clear existing defaults for this supplier
    for c in await list_supplier_chats(session, supplier_id):
        if c.is_default:
            c.is_default = False
    chat.is_default = True
    chat.active = True
    await session.flush()
    return chat


async def toggle_chat_active(
    session: AsyncSession,
    supplier_id: int,
    chat_id: int,
) -> SupplierChat:
    result = await session.execute(
        select(SupplierChat).where(
            SupplierChat.supplier_id == supplier_id,
            SupplierChat.chat_id == chat_id,
            SupplierChat.chat_type != SupplierChatType.business_dm,
        )
    )
    chat = result.scalar_one_or_none()
    if chat is None:
        raise SupplierNotFoundError(supplier_id)
    chat.active = not chat.active
    if not chat.active:
        chat.is_default = False
    await session.flush()
    return chat


async def bind_pending_chat_as_supplier(
    session: AsyncSession,
    *,
    chat_id: int,
    supplier_id: int,
    bound_by_owner_id: int,
) -> SupplierChat:
    pending = await session.get(PendingChat, chat_id)
    if pending is None:
        raise UnknownPendingChatError(chat_id)

    role = await chat_role(session, chat_id)
    if role in ("client_group", "supplier_chat"):
        raise ChatConflictError(role)

    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)

    chat_type = SupplierChatType(pending.chat_type.value)
    chat = SupplierChat(
        supplier_id=supplier_id,
        chat_id=chat_id,
        chat_type=chat_type,
        title=pending.title,
        is_default=False,
        active=True,
        bound_by_owner_id=bound_by_owner_id,
    )
    session.add(chat)
    await session.delete(pending)
    await session.flush()
    return chat


async def bind_pending_chat_as_client_group(
    session: AsyncSession,
    *,
    chat_id: int,
    title: str | None,
    bound_by_owner_id: int,
) -> ClientGroup:
    pending = await session.get(PendingChat, chat_id)
    if pending is None:
        raise UnknownPendingChatError(chat_id)

    role = await chat_role(session, chat_id)
    if role in ("client_group", "supplier_chat"):
        raise ChatConflictError(role)

    result = await session.execute(
        select(ClientGroup).where(ClientGroup.chat_id == chat_id)
    )
    existing = result.scalar_one_or_none()
    if existing is not None:
        existing.active = True
        existing.title = title or existing.title or pending.title
        existing.bound_by_owner_id = bound_by_owner_id
        group = existing
    else:
        group = ClientGroup(
            chat_id=chat_id,
            title=title or pending.title,
            active=True,
            bound_by_owner_id=bound_by_owner_id,
        )
        session.add(group)
    await session.delete(pending)
    await session.flush()
    return group


async def list_client_groups(session: AsyncSession) -> list[ClientGroup]:
    result = await session.execute(
        select(ClientGroup).order_by(ClientGroup.title.asc(), ClientGroup.id.asc())
    )
    return list(result.scalars().all())


async def toggle_client_group(
    session: AsyncSession,
    group_id: int,
) -> ClientGroup:
    group = await session.get(ClientGroup, group_id)
    if group is None:
        raise SupplierNotFoundError(group_id)
    group.active = not group.active
    await session.flush()
    return group


async def set_dialog(
    session: AsyncSession,
    *,
    telegram_id: int,
    state: str,
    payload: dict[str, Any] | None = None,
) -> AdminDialog:
    dialog = await session.get(AdminDialog, telegram_id)
    if dialog is None:
        dialog = AdminDialog(telegram_id=telegram_id)
        session.add(dialog)
    dialog.state = state
    dialog.payload = payload or {}
    dialog.expires_at = _now() + _DIALOG_TTL
    await session.flush()
    return dialog


async def get_dialog(session: AsyncSession, telegram_id: int) -> AdminDialog | None:
    dialog = await session.get(AdminDialog, telegram_id)
    if dialog is None:
        return None
    if dialog.expires_at < _now():
        await session.delete(dialog)
        await session.flush()
        return None
    return dialog


async def clear_dialog(session: AsyncSession, telegram_id: int) -> None:
    dialog = await session.get(AdminDialog, telegram_id)
    if dialog is not None:
        await session.delete(dialog)
        await session.flush()


async def upsert_pending_chat(
    session: AsyncSession,
    *,
    chat_id: int,
    chat_type: str,
    title: str | None,
    invited_by_tg_id: int | None,
) -> PendingChat:
    pending = await session.get(PendingChat, chat_id)
    if pending is None:
        pending = PendingChat(chat_id=chat_id)
        session.add(pending)
    pending.chat_type = SupplierChatType(chat_type)
    pending.title = title or pending.title
    pending.invited_by_tg_id = invited_by_tg_id
    pending.created_at = _now()
    await session.flush()
    return pending


async def delete_pending_chat(session: AsyncSession, chat_id: int) -> None:
    pending = await session.get(PendingChat, chat_id)
    if pending is not None:
        await session.delete(pending)
        await session.flush()


async def bind_supplier_price_channel(
    session: AsyncSession,
    *,
    supplier_id: int,
    channel_id: int,
    username: str | None,
) -> Supplier:
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)

    result = await session.execute(
        select(Supplier).where(
            Supplier.price_channel_id == channel_id,
            Supplier.id != supplier_id,
        )
    )
    if result.scalar_one_or_none() is not None:
        raise PriceChannelBusyError(channel_id)

    if supplier.price_channel_id != channel_id:
        supplier.last_price_sync_at = None
    supplier.price_channel_id = channel_id
    supplier.price_channel_username = username
    await session.flush()
    return supplier


async def unbind_supplier_price_channel(
    session: AsyncSession,
    supplier_id: int,
) -> Supplier:
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None:
        raise SupplierNotFoundError(supplier_id)
    supplier.price_channel_id = None
    supplier.price_channel_username = None
    supplier.last_price_sync_at = None
    await session.flush()
    return supplier


async def unbind_suppliers_by_price_channel(
    session: AsyncSession,
    channel_id: int,
) -> int:
    result = await session.execute(
        select(Supplier).where(Supplier.price_channel_id == channel_id)
    )
    suppliers = list(result.scalars().all())
    for supplier in suppliers:
        supplier.price_channel_id = None
        supplier.price_channel_username = None
        supplier.last_price_sync_at = None
    if suppliers:
        await session.flush()
    return len(suppliers)


async def list_requests(session: AsyncSession) -> list[Request]:
    """Newest requests first for the owner menu."""
    result = await session.execute(select(Request).order_by(Request.id.desc()))
    return list(result.scalars().all())


async def get_request(session: AsyncSession, request_id: int) -> Request | None:
    return await session.get(Request, request_id)


async def list_business_connections(session: AsyncSession) -> list[BusinessConnection]:
    result = await session.execute(
        select(BusinessConnection).order_by(BusinessConnection.tg_user_id.asc())
    )
    return list(result.scalars().all())


async def list_business_dm_suppliers(
    session: AsyncSession,
) -> list[tuple[Supplier, SupplierChat]]:
    result = await session.execute(
        select(Supplier, SupplierChat)
        .join(SupplierChat, SupplierChat.supplier_id == Supplier.id)
        .where(SupplierChat.chat_type == SupplierChatType.business_dm)
        .order_by(Supplier.id.asc(), SupplierChat.id.asc())
    )
    return [(row[0], row[1]) for row in result.all()]

