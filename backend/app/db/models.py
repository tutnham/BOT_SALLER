"""SQLAlchemy 2.x models — one-to-one with TECHNICAL_DOCUMENTATION.md §6 DDL."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

# --- PostgreSQL ENUMs (native) -------------------------------------------------


class RequestStatus(str, enum.Enum):
    open = "open"
    awaiting_answers = "awaiting_answers"
    priced = "priced"
    bargaining = "bargaining"
    needs_recheck = "needs_recheck"
    closed = "closed"
    cancelled = "cancelled"


class RequestBatchStatus(str, enum.Enum):
    draft = "draft"
    awaiting_confirmation = "awaiting_confirmation"
    awaiting_quotes = "awaiting_quotes"
    partially_priced = "partially_priced"
    ready = "ready"
    published = "published"
    closed = "closed"
    cancelled = "cancelled"


class RequestPriceState(str, enum.Enum):
    unknown = "unknown"
    known_today = "known_today"
    collecting = "collecting"
    provisional = "provisional"
    finalized = "finalized"
    published = "published"
    unresolved = "unresolved"


class PriceSelectionStatus(str, enum.Enum):
    provisional = "provisional"
    proposed = "proposed"
    final = "final"
    published = "published"
    superseded = "superseded"
    invalidated = "invalidated"


class RfqItemDeliveryStatus(str, enum.Enum):
    pending = "pending"
    sent = "sent"
    failed = "failed"


class QuoteSource(str, enum.Enum):
    regex = "regex"
    llm = "llm"
    manual = "manual"
    operator_corrected = "operator_corrected"


class DealOutcome(str, enum.Enum):
    won = "won"
    lost = "lost"
    cancelled = "cancelled"


class MessageKind(str, enum.Enum):
    ask = "ask"
    bargain = "bargain"
    recheck = "recheck"


class MessageSendStatus(str, enum.Enum):
    pending = "pending"
    sent = "sent"
    failed = "failed"


class WebhookInboxStatus(str, enum.Enum):
    pending = "pending"
    processing = "processing"
    done = "done"
    dead = "dead"


class TelegramOutboxStatus(str, enum.Enum):
    pending = "pending"
    processing = "processing"
    sent = "sent"
    failed = "failed"
    dead = "dead"
    uncertain = "uncertain"


def _pg_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """Native PG ENUM using enum *values* (lowercase) to match DDL §6."""
    return Enum(
        enum_cls,
        name=name,
        native_enum=True,
        values_callable=lambda members: [m.value for m in members],
    )


request_status_enum = _pg_enum(RequestStatus, "request_status")
quote_source_enum = _pg_enum(QuoteSource, "quote_source")
deal_outcome_enum = _pg_enum(DealOutcome, "deal_outcome")
message_kind_enum = _pg_enum(MessageKind, "message_kind")


# --- Tables --------------------------------------------------------------------


class Owner(Base):
    __tablename__ = "owners"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(Text)
    dm_ok: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    requests: Mapped[list[Request]] = relationship(back_populates="employee")


class ProductCategory(str, enum.Enum):
    apple = "apple"
    samsung = "samsung"
    power_station = "power_station"
    other = "other"


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    rfq_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    dm_ok: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    price_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    price_channel_username: Mapped[str | None] = mapped_column(Text)
    last_price_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bot_source_key: Mapped[str | None] = mapped_column(Text, unique=True)
    bot_peer_id: Mapped[int | None] = mapped_column(BigInteger)
    bot_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    bot_business_connection_id: Mapped[str | None] = mapped_column(Text)
    bot_last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bot_last_collect_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    chats: Mapped[list[SupplierChat]] = relationship(
        back_populates="supplier",
        cascade="all, delete-orphan",
    )
    categories: Mapped[list[SupplierCategory]] = relationship(
        back_populates="supplier",
        cascade="all, delete-orphan",
    )


class SupplierCategory(Base):
    __tablename__ = "supplier_categories"
    __table_args__ = (
        CheckConstraint(
            "category IN ('apple', 'samsung', 'power_station', 'other')",
            name="ck_supplier_categories_category",
        ),
    )

    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id", ondelete="CASCADE"), primary_key=True
    )
    category: Mapped[str] = mapped_column(Text, primary_key=True)

    supplier: Mapped[Supplier] = relationship(back_populates="categories")


class BusinessConnection(Base):
    """Telegram Business bot connection to a client's Premium account."""

    __tablename__ = "business_connections"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tg_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    business_connection_id: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    can_reply: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    can_read_messages: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    raw_rights: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class SupplierChatType(str, enum.Enum):
    private = "private"
    group = "group"
    supergroup = "supergroup"
    business_dm = "business_dm"


class SupplierChat(Base):
    __tablename__ = "supplier_chats"
    __table_args__ = (
        UniqueConstraint("chat_id", "chat_type", name="uq_supplier_chats_chat_id_type"),
        Index(
            "ix_supplier_chats_default",
            "supplier_id",
            unique=True,
            postgresql_where=sa_text("is_default = true"),
        ),
        Index("ix_supplier_chats_business_connection_id", "business_connection_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_type: Mapped[SupplierChatType] = mapped_column(
        _pg_enum(SupplierChatType, "supplier_chat_type"),
        nullable=False,
    )
    title: Mapped[str | None] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    bound_by_owner_id: Mapped[int | None] = mapped_column(BigInteger)
    business_connection_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    supplier: Mapped[Supplier] = relationship(back_populates="chats")


class PendingChat(Base):
    __tablename__ = "pending_chats"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_type: Mapped[SupplierChatType] = mapped_column(
        _pg_enum(SupplierChatType, "supplier_chat_type"),
        nullable=False,
    )
    title: Mapped[str | None] = mapped_column(Text)
    invited_by_tg_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AdminDialog(Base):
    __tablename__ = "admin_dialogs"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now() + interval '15 minutes'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierBindSessionStatus(str, enum.Enum):
    pending = "pending"
    resolved = "resolved"
    ignored = "ignored"
    expired = "expired"
    cancelled = "cancelled"


class SupplierBindSession(Base):
    """One bind session per ambiguous inbound supplier price message."""

    __tablename__ = "supplier_bind_sessions"
    __table_args__ = (
        UniqueConstraint("message_in_id", name="uq_supplier_bind_sessions_message_in_id"),
        Index("ix_supplier_bind_sessions_supplier_status", "supplier_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id", ondelete="CASCADE"), nullable=False
    )
    message_in_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages_in.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    business_connection_id: Mapped[str | None] = mapped_column(Text)
    candidate_request_ids: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'[]'::jsonb")
    )
    current_candidate_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=sa_text("'pending'"))
    resolution_method: Mapped[str | None] = mapped_column(Text)
    resolved_request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("requests.id", ondelete="SET NULL")
    )
    resolved_by_telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupplierBindPrompt(Base):
    """Pending supplier confirmation for ambiguous price without Telegram reply."""

    __tablename__ = "supplier_bind_prompts"

    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id", ondelete="CASCADE"), primary_key=True
    )
    message_in_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages_in.id", ondelete="CASCADE"), nullable=False
    )
    request_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("requests.id"), nullable=False
    )
    pending_request_ids: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'[]'::jsonb")
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    business_connection_id: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierBindToken(Base):
    __tablename__ = "supplier_bind_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    created_by_owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ClientGroup(Base):
    __tablename__ = "client_groups"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    bound_by_owner_id: Mapped[int | None] = mapped_column(BigInteger)
    # Завершённость беседы в мини-аппе. Не то же, что active: active — kill-switch
    # владельца для бота, closed_at — только видимость ленты и счётчиков.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ClientGroupAssignment(Base):
    __tablename__ = "client_group_assignments"

    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True
    )
    client_group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("client_groups.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ClientGroupRead(Base):
    """Личная метка прочтения беседы.

    Ключ — телеграм-id актора, а не ``employee_id``: у владельца ``employee_id``
    отсутствует, а доступ к беседам он имеет. Ключ — ``chat_id``, а не
    ``client_group_id``: группу можно отвязать, не стирая прочитанное (см.
    ``ClientGroupMessage``). Маркер — id сообщения, а не время: он ложится на
    индекс ``ix_client_group_messages_chat_id(chat_id, id)`` и не зависит от часов.
    """

    __tablename__ = "client_group_reads"

    actor_telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    last_read_message_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=sa_text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RequestBatch(Base):
    __tablename__ = "request_batches"
    __table_args__ = (Index("ix_request_batches_employee_id", "employee_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    group_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id"), nullable=False
    )
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa_text("'draft'"),
    )
    items_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("0"))
    items_priced: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("0"))
    items_unresolved: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("1"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    selection_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )

    employee: Mapped[Employee] = relationship()
    requests: Mapped[list[Request]] = relationship(back_populates="batch")


class Request(Base):
    __tablename__ = "requests"
    __table_args__ = (
        Index("ix_requests_employee_id", "employee_id"),
        Index(
            "ix_requests_status_sku_price_state",
            "status",
            "canonical_sku_key",
            "price_state",
        ),
        Index("ix_requests_canonical_sku_key", "canonical_sku_key"),
        Index("ix_requests_group_chat_id", "group_chat_id"),
        Index(
            "uq_requests_batch_line_no",
            "batch_id",
            "line_no",
            unique=True,
            postgresql_where=sa_text("batch_id IS NOT NULL AND line_no IS NOT NULL"),
        ),
        CheckConstraint(
            "normalization_confidence IS NULL OR "
            "(normalization_confidence >= 0 AND normalization_confidence <= 1)",
            name="ck_requests_normalization_confidence",
        ),
        CheckConstraint(
            "requested_qty IS NULL OR requested_qty > 0",
            name="ck_requests_requested_qty_positive",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    group_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("employees.id"), nullable=False
    )
    batch_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("request_batches.id", ondelete="SET NULL")
    )
    line_no: Mapped[int | None] = mapped_column(Integer)
    source_line: Mapped[str | None] = mapped_column(Text)
    canonical_sku_key: Mapped[str | None] = mapped_column(Text)
    normalizer_version: Mapped[str | None] = mapped_column(Text)
    normalization_confidence: Mapped[float | None] = mapped_column(REAL)
    requested_qty: Mapped[int | None] = mapped_column(Integer)
    price_state: Mapped[str | None] = mapped_column(String(32))
    quote_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("1"))
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[RequestStatus] = mapped_column(
        request_status_enum,
        nullable=False,
        server_default=sa_text("'open'::request_status"),
    )
    recheck_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    employee: Mapped[Employee] = relationship(back_populates="requests")
    batch: Mapped[RequestBatch | None] = relationship(back_populates="requests")
    messages_out: Mapped[list[MessageOut]] = relationship(back_populates="request")
    messages_in: Mapped[list[MessageIn]] = relationship(back_populates="request")
    quotes: Mapped[list[Quote]] = relationship(back_populates="request")
    deals: Mapped[list[Deal]] = relationship(back_populates="request")
    price_selections: Mapped[list[RequestPriceSelection]] = relationship(
        back_populates="request"
    )


class MessageOut(Base):
    __tablename__ = "messages_out"
    __table_args__ = (
        Index(
            "uq_messages_out_bot_route",
            "chat_id",
            "tg_message_id",
            unique=True,
            postgresql_where=sa_text("business_connection_id IS NULL"),
        ),
        Index(
            "uq_messages_out_business_route",
            "business_connection_id",
            "chat_id",
            "tg_message_id",
            unique=True,
            postgresql_where=sa_text("business_connection_id IS NOT NULL"),
        ),
        CheckConstraint(
            "send_status IN ('pending', 'sent', 'failed')",
            name="ck_messages_out_send_status",
        ),
        Index("ix_messages_out_request_id", "request_id"),
        Index("ix_messages_out_supplier_request", "supplier_id", "request_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("requests.id")
    )
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[MessageKind] = mapped_column(message_kind_enum, nullable=False)
    business_connection_id: Mapped[str | None] = mapped_column(Text)
    send_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default=sa_text("'sent'"),
    )
    error_text: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    request: Mapped[Request | None] = relationship(back_populates="messages_out")
    supplier: Mapped[Supplier] = relationship()


class MessageIn(Base):
    __tablename__ = "messages_in"
    __table_args__ = (
        Index(
            "uq_messages_in_bot_route",
            "chat_id",
            "tg_message_id",
            unique=True,
            postgresql_where=sa_text("business_connection_id IS NULL"),
        ),
        Index(
            "uq_messages_in_business_route",
            "business_connection_id",
            "chat_id",
            "tg_message_id",
            unique=True,
            postgresql_where=sa_text("business_connection_id IS NOT NULL"),
        ),
        Index("ix_messages_in_request_id", "request_id"),
        Index("ix_messages_in_supplier_id", "supplier_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("requests.id")
    )
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    tg_message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    business_connection_id: Mapped[str | None] = mapped_column(Text)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    bind_method: Mapped[str | None] = mapped_column(Text)
    bind_status: Mapped[str | None] = mapped_column(Text)
    bind_score: Mapped[float | None] = mapped_column(REAL)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_text_previous: Mapped[str | None] = mapped_column(Text)

    request: Mapped[Request | None] = relationship(back_populates="messages_in")
    supplier: Mapped[Supplier] = relationship()
    items: Mapped[list[SupplierMessageItem]] = relationship(back_populates="message_in")


class SupplierMessageItem(Base):
    __tablename__ = "supplier_message_items"
    __table_args__ = (
        sa.UniqueConstraint("message_in_id", "line_no", name="uq_supplier_message_items_line"),
        Index(
            "ix_supplier_message_items_pending",
            "bind_status",
            postgresql_where=sa_text("bind_status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_in_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages_in.id", ondelete="CASCADE"), nullable=False
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    parsed_json: Mapped[dict | None] = mapped_column(JSONB)
    parsed_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    parse_method: Mapped[str | None] = mapped_column(Text)
    bind_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    bind_method: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("requests.id", ondelete="SET NULL")
    )
    confidence: Mapped[float | None] = mapped_column(REAL)
    conflict_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    message_in: Mapped[MessageIn] = relationship(back_populates="items")
    request: Mapped[Request | None] = relationship()


class QuotePriceEvent(Base):
    __tablename__ = "quote_price_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    quote_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("quotes.id", ondelete="CASCADE"), nullable=False
    )
    old_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    new_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    message_in_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("messages_in.id", ondelete="SET NULL")
    )
    item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("supplier_message_items.id", ondelete="SET NULL")
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Quote(Base):
    __tablename__ = "quotes"
    __table_args__ = (
        UniqueConstraint("request_id", "supplier_id"),
        Index("ix_quotes_supplier_id", "supplier_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("requests.id"), nullable=False
    )
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    price_initial: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    price_bargain: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    qty: Mapped[int | None] = mapped_column(Integer)
    available: Mapped[bool | None] = mapped_column(Boolean)
    condition: Mapped[str | None] = mapped_column(Text)
    source: Mapped[QuoteSource] = mapped_column(quote_source_enum, nullable=False)
    confidence: Mapped[float | None] = mapped_column(REAL)
    markup_rub: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    price_final: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    markup_rule_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("markup_rules.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    request: Mapped[Request] = relationship(back_populates="quotes")
    supplier: Mapped[Supplier] = relationship()
    markup_rule: Mapped[MarkupRule | None] = relationship()


class Deal(Base):
    __tablename__ = "deals"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_deals_request_id"),
        Index("ix_deals_request_id", "request_id"),
        Index("ix_deals_chosen_supplier_id", "chosen_supplier_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("requests.id"), nullable=False
    )
    chosen_supplier_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("suppliers.id")
    )
    final_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    outcome: Mapped[DealOutcome | None] = mapped_column(deal_outcome_enum)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_quote_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("quotes.id", ondelete="SET NULL")
    )
    purchased_qty: Mapped[int | None] = mapped_column(Integer)
    client_unit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    override_reason: Mapped[str | None] = mapped_column(Text)
    recorded_by_employee_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="SET NULL")
    )
    selection_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("request_price_selections.id", ondelete="SET NULL")
    )

    request: Mapped[Request] = relationship(back_populates="deals")
    chosen_supplier: Mapped[Supplier | None] = relationship()
    source_quote: Mapped[Quote | None] = relationship(foreign_keys=[source_quote_id])


class RequestPriceSelection(Base):
    __tablename__ = "request_price_selections"
    __table_args__ = (
        Index("ix_request_price_selections_request_id", "request_id"),
        Index(
            "uq_request_price_selections_published",
            "request_id",
            unique=True,
            postgresql_where=sa_text("status = 'published'"),
        ),
        CheckConstraint(
            "purchase_unit_price IS NULL OR purchase_unit_price >= 0",
            name="ck_request_price_selections_purchase_nonneg",
        ),
        CheckConstraint(
            "client_unit_price IS NULL OR client_unit_price >= 0",
            name="ck_request_price_selections_client_nonneg",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("requests.id", ondelete="CASCADE"), nullable=False
    )
    batch_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("request_batches.id", ondelete="SET NULL")
    )
    canonical_sku_key: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    selected_quote_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("quotes.id", ondelete="SET NULL")
    )
    selected_supplier_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("suppliers.id", ondelete="SET NULL")
    )
    purchase_unit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    requested_qty: Mapped[int | None] = mapped_column(Integer)
    client_unit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    selection_reason: Mapped[str | None] = mapped_column(Text)
    candidate_count: Mapped[int | None] = mapped_column(Integer)
    rejected_candidates: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    selection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    selected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="SET NULL")
    )
    publication_reason: Mapped[str | None] = mapped_column(Text)
    telegram_outbox_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("telegram_outbox.id", ondelete="SET NULL")
    )
    superseded_by_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("request_price_selections.id", ondelete="SET NULL")
    )

    request: Mapped[Request] = relationship(back_populates="price_selections")
    selected_quote: Mapped[Quote | None] = relationship(foreign_keys=[selected_quote_id])


class DailySkuPrice(Base):
    __tablename__ = "daily_sku_prices"
    __table_args__ = (
        UniqueConstraint(
            "business_date",
            "canonical_sku_key",
            name="uq_daily_sku_prices_date_key",
        ),
        CheckConstraint(
            "purchase_unit_price >= 0 AND client_unit_price >= 0",
            name="ck_daily_sku_prices_nonneg",
        ),
        Index("ix_daily_sku_prices_supplier_id", "supplier_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    business_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    canonical_sku_key: Mapped[str] = mapped_column(Text, nullable=False)
    source_quote_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("quotes.id", ondelete="CASCADE"), nullable=False
    )
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    purchase_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    client_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    available: Mapped[bool | None] = mapped_column(Boolean)
    available_qty: Mapped[int | None] = mapped_column(Integer)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    normalizer_version: Mapped[str] = mapped_column(Text, nullable=False)
    selection_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("1"))
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    source_quote: Mapped[Quote] = relationship()
    supplier: Mapped[Supplier] = relationship()


class ChannelSkuPrice(Base):
    """Минимум из прайс-каналов в каноническом ключе заявок (пересобираемая проекция)."""

    __tablename__ = "channel_sku_prices"
    __table_args__ = (
        UniqueConstraint(
            "business_date",
            "canonical_sku_key",
            "currency",
            name="uq_channel_sku_prices_date_key_currency",
        ),
        CheckConstraint(
            "purchase_unit_price >= 0 AND client_unit_price >= 0 AND markup_rub >= 0",
            name="ck_channel_sku_prices_nonneg",
        ),
        Index("ix_channel_sku_prices_canonical_sku_key", "canonical_sku_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    business_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    canonical_sku_key: Mapped[str] = mapped_column(Text, nullable=False)
    sku_key: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(Text)
    storage: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str | None] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(Text)
    sim: Mapped[str | None] = mapped_column(Text)
    purchase_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    client_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    markup_rub: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    markup_rule_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("markup_rules.id", ondelete="SET NULL")
    )
    currency: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'RUB'")
    )
    supplier_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("suppliers.id"), nullable=False)
    # id канала в базе парсера: кросс-сервисный указатель, без FK.
    channel_id: Mapped[int | None] = mapped_column(BigInteger)
    parsed_item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("parsed_items.id", ondelete="SET NULL")
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    normalizer_version: Mapped[str] = mapped_column(Text, nullable=False)
    selection_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("1")
    )
    source_kind: Mapped[str | None] = mapped_column(Text)
    source_key: Mapped[str | None] = mapped_column(Text)

    supplier: Mapped[Supplier] = relationship()


class RawPrice(Base):
    __tablename__ = "raw_prices"
    __table_args__ = (Index("ix_raw_prices_supplier_id", "supplier_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    source: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'manual_message'")
    )
    source_post_id: Mapped[int | None] = mapped_column(BigInteger)
    source_message_link: Mapped[str | None] = mapped_column(Text)
    post_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    source_kind: Mapped[str | None] = mapped_column(Text)
    source_key: Mapped[str | None] = mapped_column(Text)
    source_revision: Mapped[str | None] = mapped_column(Text)
    inbox_id: Mapped[int | None] = mapped_column(BigInteger)
    collect_request_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    telegram_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    supplier_valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    supplier_valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    freshness_status: Mapped[str | None] = mapped_column(Text)

    supplier: Mapped[Supplier] = relationship()
    parsed_items: Mapped[list[ParsedItem]] = relationship(back_populates="raw_price")


class SupplierBotSourceRef(Base):
    """Целый id для callback_data: source_key в кнопку не помещается."""

    __tablename__ = "supplier_bot_source_refs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)


class SupplierBotCollectRequest(Base):
    __tablename__ = "supplier_bot_collect_requests"
    __table_args__ = (
        UniqueConstraint(
            "source_key",
            "message_id",
            "callback_data_hash",
            "business_date",
            name="uq_supplier_bot_collect_button_day",
        ),
        CheckConstraint(
            "status IN ('pending', 'collecting', 'done', 'unknown', 'denied', 'cancelled')",
            name="ck_supplier_bot_collect_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    callback_data_hash: Mapped[str] = mapped_column(Text, nullable=False)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    operator_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    error_code: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierBotInbox(Base):
    __tablename__ = "supplier_bot_inbox"
    __table_args__ = (
        UniqueConstraint("source_key", "source_revision", name="uq_supplier_bot_inbox_revision"),
        CheckConstraint(
            "ingest_channel IN ('feed_snapshot', 'business_update', 'staff_click')",
            name="ck_supplier_bot_inbox_channel",
        ),
        CheckConstraint(
            "completeness_status IN ('complete', 'incomplete', 'ambiguous')",
            name="ck_supplier_bot_inbox_completeness",
        ),
        CheckConstraint(
            "freshness_status IN ('fresh', 'stale', 'unknown')",
            name="ck_supplier_bot_inbox_freshness",
        ),
        Index("ix_supplier_bot_inbox_supplier_day", "backend_supplier_id", "business_date"),
        Index("ix_supplier_bot_inbox_channel_ack", "ingest_channel", "acked_at"),
        Index("ix_supplier_bot_inbox_collect", "collect_request_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    backend_supplier_id: Mapped[int | None] = mapped_column(BigInteger)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    ingest_channel: Mapped[str] = mapped_column(Text, nullable=False)
    source_revision: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    parts_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("0"))
    completeness_status: Mapped[str] = mapped_column(Text, nullable=False)
    freshness_status: Mapped[str] = mapped_column(Text, nullable=False)
    telegram_first_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collect_request_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    raw_price_id: Mapped[int | None] = mapped_column(BigInteger)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(Text)


class SupplierBotButtonRef(Base):
    __tablename__ = "supplier_bot_button_refs"
    __table_args__ = (
        UniqueConstraint(
            "source_ref_id",
            "button_hash",
            "business_date",
            name="uq_supplier_bot_button_hash_day",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_ref_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("supplier_bot_source_refs.id", ondelete="CASCADE"), nullable=False
    )
    button_hash: Mapped[int] = mapped_column(Integer, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    callback_data: Mapped[str] = mapped_column(Text, nullable=False)
    button_text: Mapped[str] = mapped_column(Text, nullable=False, server_default=sa_text("''"))
    business_date: Mapped[date] = mapped_column(Date, nullable=False)


class ParsedItem(Base):
    __tablename__ = "parsed_items"
    __table_args__ = (
        Index("ix_parsed_items_raw_price_id", "raw_price_id"),
        Index("ix_parsed_items_sku_key", "sku_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    raw_price_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("raw_prices.id"), nullable=False
    )
    sku_key: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(Text)
    brand: Mapped[str | None] = mapped_column(Text)
    family: Mapped[str | None] = mapped_column(Text)
    generation: Mapped[str | None] = mapped_column(Text)
    variant: Mapped[str | None] = mapped_column(Text)
    storage: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str | None] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(Text)
    sim: Mapped[str | None] = mapped_column(Text)
    condition: Mapped[str | None] = mapped_column(Text)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'RUB'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    raw_price: Mapped[RawPrice] = relationship(back_populates="parsed_items")


class MarkupRule(Base):
    __tablename__ = "markup_rules"
    __table_args__ = (
        UniqueConstraint("rule_key", name="uq_markup_rules_rule_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    markup_fixed: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    markup_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    markup_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    rule_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    brand: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_pattern: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PriceListDraft(Base):
    __tablename__ = "price_list_drafts"
    __table_args__ = (
        Index(
            "ix_price_list_drafts_status_approved_at",
            "status",
            "approved_at",
            postgresql_ops={"approved_at": "DESC NULLS LAST"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # list[dict], not dict|list: SQLAlchemy 2 + py3.11 ForwardRef crash (Coolify image)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    review_sources: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'pending'")
    )
    approved_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employees.id")
    )
    approved_by_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PriceListItem(Base):
    """Одна клиентская позиция утверждённого или чернового прайса.

    Пустой слот хранится пустой строкой, чтобы уникальность не разъезжалась на NULL.
    ``price`` — цена для клиента, уже с наценкой.
    """

    __tablename__ = "price_list_items"
    __table_args__ = (
        UniqueConstraint(
            "draft_id",
            "brand",
            "family",
            "generation",
            "variant",
            "storage",
            "color",
            "region",
            "sim",
            "sku_key",
            name="uq_price_list_items_position",
        ),
        Index("ix_price_list_items_tree", "draft_id", "family", "generation"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("price_list_drafts.id", ondelete="CASCADE"), nullable=False
    )
    brand: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    family: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    generation: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    variant: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    storage: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    color: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    region: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    sim: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False, server_default=sa_text("'RUB'"))
    sku_key: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PricePublishChannel(Base):
    """Канал публикации утверждённого прайса (реестр вместо только env)."""

    __tablename__ = "price_publish_channels"
    __table_args__ = (
        UniqueConstraint("chat_id", name="uq_price_publish_channels_chat_id"),
        Index("ix_price_publish_channels_active", "active"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'manual'")
    )
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    created_by_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ParseCache(Base):
    __tablename__ = "parse_cache"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    content_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    model_used: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RequestAiDecision(Base):
    """Jev shadow/auto decisions for binding client request lines to price-list SKU."""

    __tablename__ = "request_ai_decisions"
    __table_args__ = (
        Index("ix_request_ai_decisions_request", "request_id"),
        Index("ix_request_ai_decisions_provider_created", "provider", "created_at"),
        Index("ix_request_ai_decisions_shadow_action", "shadow_mode", "actual_action"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("requests.id", ondelete="SET NULL"), nullable=True
    )
    source_line: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_set_hash: Mapped[str] = mapped_column(Text, nullable=False)
    shadow_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sa_text("true"))
    price_request_probability: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    chosen_sku_key: Mapped[str | None] = mapped_column(Text)
    binding_confidence: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False)
    actual_action: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    heuristic_top_sku: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierAiDecision(Base):
    """Jev/TypeSafe classification audit. Not a quote or a deal."""

    __tablename__ = "supplier_ai_decisions"
    __table_args__ = (
        Index("ix_supplier_ai_decisions_message_in", "message_in_id"),
        Index("ix_supplier_ai_decisions_provider_created", "provider", "created_at"),
        Index("ix_supplier_ai_decisions_shadow_action", "shadow_mode", "actual_action"),
        Index(
            "uq_supplier_ai_decisions_cache",
            "message_in_id",
            "line_no",
            "input_hash",
            "candidate_set_hash",
            "model",
            "prompt_version",
            "schema_version",
            unique=True,
            postgresql_where=sa_text("error_code IS NULL AND superseded_at IS NULL"),
        ),
        Index(
            "ix_supplier_ai_decisions_review_pending",
            "review_outcome",
            postgresql_where=sa_text("review_outcome IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_in_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("messages_in.id", ondelete="CASCADE"), nullable=False
    )
    supplier_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("suppliers.id"), nullable=False
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("1"))
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_set_hash: Mapped[str] = mapped_column(Text, nullable=False)
    message_class: Mapped[str | None] = mapped_column(Text)
    price_probability: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    selected_request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("requests.id", ondelete="SET NULL")
    )
    selected_probability: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    second_probability: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    recommended_action: Mapped[str | None] = mapped_column(Text)
    actual_action: Mapped[str | None] = mapped_column(Text)
    reason_code: Mapped[str | None] = mapped_column(Text)
    shadow_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    from_cache: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employees.id", ondelete="SET NULL")
    )
    review_outcome: Mapped[str | None] = mapped_column(Text)

    message_in: Mapped[MessageIn] = relationship()
    supplier: Mapped[Supplier] = relationship()


class ReportCache(Base):
    __tablename__ = "report_cache"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    period_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    formatted_text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class WebhookInbox(Base):
    __tablename__ = "webhook_inbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'done', 'dead')",
            name="ck_webhook_inbox_status",
        ),
        Index("ix_webhook_inbox_claim", "status", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tg_update_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("0"))
    lease_owner: Mapped[str | None] = mapped_column(Text)
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(BigInteger)
    resolution_reason: Mapped[str | None] = mapped_column(Text)
    replay_of_id: Mapped[int | None] = mapped_column(BigInteger)


class TelegramOutbox(Base):
    __tablename__ = "telegram_outbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'sent', 'failed', 'dead', 'uncertain')",
            name="ck_telegram_outbox_status",
        ),
        Index("ix_telegram_outbox_claim", "status", "next_attempt_at"),
        Index("ix_telegram_outbox_request_id", "request_id"),
        Index("ix_telegram_outbox_chat_id", "chat_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dedupe_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    supplier_id: Mapped[int | None] = mapped_column(BigInteger)
    request_id: Mapped[int | None] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    business_connection_id: Mapped[str | None] = mapped_column(Text)
    parse_mode: Mapped[str | None] = mapped_column(Text)
    reply_markup: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=sa_text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa_text("0"))
    lease_owner: Mapped[str | None] = mapped_column(Text)
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger)
    message_out_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("messages_out.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(BigInteger)
    resolution_reason: Mapped[str | None] = mapped_column(Text)
    replay_of_id: Mapped[int | None] = mapped_column(BigInteger)


class UpdateLog(Base):
    __tablename__ = "update_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tg_update_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AppSetting(Base):
    """Runtime-mutable configuration keyed by a lower_snake_case string."""

    __tablename__ = "app_settings"
    __table_args__ = (Index("ix_app_settings_updated_by", "updated_by"),)

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("owners.id"), nullable=True
    )


class BillingReminder(Base):
    """Idempotency log for periodic billing reminders by (kind, period_key)."""

    __tablename__ = "billing_reminders"
    __table_args__ = (
        Index(
            "ix_billing_reminders_kind_period_key",
            "kind",
            "period_key",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    period_key: Mapped[str] = mapped_column(Text, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    chat_ids: Mapped[list[int]] = mapped_column(JSONB, nullable=False)


class ProcessHeartbeat(Base):
    """Liveness of web, worker, and scheduler processes. Not a business table."""

    __tablename__ = "process_heartbeats"

    process_type: Mapped[str] = mapped_column(Text, primary_key=True)
    instance_id: Mapped[str] = mapped_column(Text, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    app_version: Mapped[str] = mapped_column(Text, nullable=False)
    commit_sha: Mapped[str] = mapped_column(Text, nullable=False)


class JobRun(Base):
    """Recent cron outcomes for the owner error screen and /health/details."""

    __tablename__ = "job_runs"
    __table_args__ = (
        Index("ix_job_runs_job_name_started_at", "job_name", "started_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_type: Mapped[str | None] = mapped_column(Text)


class ClientGroupMessage(Base):
    """Разговор в клиентской группе: то, что роутер сознательно игнорирует.

    ``messages_in``/``messages_out`` для этого не годятся: там ``supplier_id``
    обязателен, а у клиентской беседы поставщика нет. FK на ``client_groups``
    нет по той же причине, что и у ``requests.group_chat_id``: группу можно
    отвязать, не стирая историю переписки.
    """

    __tablename__ = "client_group_messages"
    __table_args__ = (
        CheckConstraint(
            "direction IN ('inbound', 'outbound')",
            name="ck_client_group_messages_direction",
        ),
        Index(
            "uq_client_group_messages_tg_msg",
            "chat_id",
            "tg_message_id",
            unique=True,
            postgresql_where=sa_text("tg_message_id IS NOT NULL"),
        ),
        Index(
            "uq_client_group_messages_dedupe",
            "dedupe_key",
            unique=True,
            postgresql_where=sa_text("dedupe_key IS NOT NULL"),
        ),
        Index("ix_client_group_messages_chat_id", "chat_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    client_group_id: Mapped[int | None] = mapped_column(BigInteger)
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger)
    direction: Mapped[str] = mapped_column(Text, nullable=False)
    from_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    dedupe_key: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MiniAppSubmission(Base):
    """Actor-scoped HTTP submissions; response and business writes commit together."""

    __tablename__ = "miniapp_submissions"
    __table_args__ = (
        UniqueConstraint("actor_telegram_id", "idempotency_key", name="uq_miniapp_submission_actor_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AdminAuditLog(Base):
    """Operator actions. No foreign keys, so business deletes cannot erase it."""

    __tablename__ = "admin_audit_log"
    __table_args__ = (Index("ix_admin_audit_log_actor_telegram_id", "actor_telegram_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str] = mapped_column(Text, nullable=False)
    previous_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    new_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    correlation_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
