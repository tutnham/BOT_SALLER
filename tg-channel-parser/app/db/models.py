"""SQLAlchemy models — TG_CHANNEL_PARSER_DOCUMENTATION.md §9 DDL."""

from __future__ import annotations

import enum
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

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
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class ParserContentType(str, enum.Enum):
    text = "text"
    photo = "photo"
    video = "video"
    document = "document"
    audio = "audio"
    voice = "voice"
    media_group = "media_group"
    other = "other"


class ParserStatus(str, enum.Enum):
    new = "new"
    downloaded = "downloaded"
    processing = "processing"
    processed = "processed"
    failed = "failed"


class ParserTaskType(str, enum.Enum):
    download_media = "download_media"
    ai_process = "ai_process"
    resolve_channel = "resolve_channel"
    # B4: повторный backfill истории после сбоя при resolve канала
    backfill_channel = "backfill_channel"
    channel_publish = "channel_publish"


class ParserChannelStatus(str, enum.Enum):
    pending = "pending"
    active = "active"
    failed = "failed"


class ParserMediaType(str, enum.Enum):
    photo = "photo"
    video = "video"
    document = "document"
    audio = "audio"
    voice = "voice"


class ParserStorageBackend(str, enum.Enum):
    local = "local"
    s3 = "s3"


class ParserChannelPurpose(str, enum.Enum):
    monitoring = "monitoring"
    supplier_price_source = "supplier_price_source"


def _pg_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    return Enum(
        enum_cls,
        name=name,
        native_enum=True,
        values_callable=lambda members: [m.value for m in members],
    )


parser_content_type_enum = _pg_enum(ParserContentType, "parser_content_type")
parser_status_enum = _pg_enum(ParserStatus, "parser_status")
parser_task_type_enum = _pg_enum(ParserTaskType, "parser_task_type")
parser_channel_status_enum = _pg_enum(ParserChannelStatus, "parser_channel_status")
parser_media_type_enum = _pg_enum(ParserMediaType, "parser_media_type")
parser_storage_backend_enum = _pg_enum(ParserStorageBackend, "parser_storage_backend")
parser_channel_purpose_enum = _pg_enum(ParserChannelPurpose, "parser_channel_purpose")


class ParserChannel(Base):
    __tablename__ = "parser_channels"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger, unique=True, nullable=True
    )
    username: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    purpose: Mapped[ParserChannelPurpose] = mapped_column(
        parser_channel_purpose_enum,
        nullable=False,
        server_default=sa_text("'monitoring'"),
    )
    status: Mapped[ParserChannelStatus] = mapped_column(
        parser_channel_status_enum,
        nullable=False,
        server_default=sa_text("'active'"),
    )
    error_text: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    last_synced_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    posts: Mapped[list[ParserPost]] = relationship(back_populates="channel")


class ParserPost(Base):
    __tablename__ = "parser_posts"
    __table_args__ = (
        UniqueConstraint(
            "channel_id", "message_id", name="uq_parser_posts_channel_message"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("parser_channels.channel_id"),
        nullable=False,
    )
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    grouped_id: Mapped[int | None] = mapped_column(BigInteger)
    post_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_type: Mapped[ParserContentType] = mapped_column(
        parser_content_type_enum, nullable=False
    )
    raw_text: Mapped[str | None] = mapped_column(Text)
    message_link: Mapped[str | None] = mapped_column(Text)
    raw_metadata: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[ParserStatus] = mapped_column(
        parser_status_enum, nullable=False, server_default=sa_text("'new'")
    )
    excluded: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    excluded_reason: Mapped[str | None] = mapped_column(Text)
    excluded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Дата последнего редактирования поста в канале (B1): backend перечитывает прайс
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_text: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    channel: Mapped[ParserChannel] = relationship(back_populates="posts")
    media_files: Mapped[list[ParserMediaFile]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )
    tasks: Mapped[list[ParserTask]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )
    ai_results: Mapped[list[ParserAiResult]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )


class ParserMediaFile(Base):
    __tablename__ = "parser_media_files"
    __table_args__ = (
        UniqueConstraint("post_id", "file_unique_id", name="uq_parser_media_post_file"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("parser_posts.id", ondelete="CASCADE"), nullable=False
    )
    media_type: Mapped[ParserMediaType] = mapped_column(
        parser_media_type_enum, nullable=False
    )
    file_unique_id: Mapped[str] = mapped_column(Text, nullable=False)
    file_id: Mapped[str | None] = mapped_column(Text)
    storage_backend: Mapped[ParserStorageBackend] = mapped_column(
        parser_storage_backend_enum, nullable=False
    )
    storage_path: Mapped[str | None] = mapped_column(Text)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    mime_type: Mapped[str | None] = mapped_column(Text)
    sha256_hash: Mapped[str | None] = mapped_column(Text)
    download_status: Mapped[ParserStatus] = mapped_column(
        parser_status_enum, nullable=False, server_default=sa_text("'new'")
    )
    error_text: Mapped[str | None] = mapped_column(Text)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    post: Mapped[ParserPost] = relationship(back_populates="media_files")


class ParserTask(Base):
    __tablename__ = "parser_tasks"
    __table_args__ = (
        Index("idx_parser_tasks_pickup", "status", "scheduled_at"),
        Index(
            "idx_parser_tasks_resolve_channel", "status", "task_type", "scheduled_at"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    post_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("parser_posts.id", ondelete="CASCADE"), nullable=True
    )
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("parser_channels.id", ondelete="CASCADE"), nullable=True
    )
    task_type: Mapped[ParserTaskType] = mapped_column(
        parser_task_type_enum, nullable=False
    )
    status: Mapped[ParserStatus] = mapped_column(
        parser_status_enum, nullable=False, server_default=sa_text("'new'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("3")
    )
    error_text: Mapped[str | None] = mapped_column(Text)
    history_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    target_ref: Mapped[str | None] = mapped_column(Text)
    payload_text: Mapped[str | None] = mapped_column(Text)
    dedupe_key: Mapped[str | None] = mapped_column(Text)
    result_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    result_title: Mapped[str | None] = mapped_column(Text)
    result_message_id: Mapped[int | None] = mapped_column(BigInteger)

    post: Mapped[ParserPost] = relationship(back_populates="tasks")


class ParserAiResult(Base):
    """Forward-compat table; MVP does not write AI results."""

    __tablename__ = "parser_ai_results"
    __table_args__ = (Index("idx_parser_ai_results_post", "post_id", "is_current"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("parser_posts.id", ondelete="CASCADE"), nullable=False
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    summary: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    entities: Mapped[Any | None] = mapped_column(JSONB)
    key_topics: Mapped[Any | None] = mapped_column(JSONB)
    toxicity_score: Mapped[float | None] = mapped_column(REAL)
    has_profanity: Mapped[bool | None] = mapped_column(Boolean)
    cleaned_text: Mapped[str | None] = mapped_column(Text)
    classification_reason: Mapped[str | None] = mapped_column(Text)
    schema_valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    model_used: Mapped[str] = mapped_column(Text, nullable=False)
    raw_ai_response: Mapped[Any | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    post: Mapped[ParserPost] = relationship(back_populates="ai_results")


class ParserRuntimeHeartbeat(Base):
    """MTProto runtime liveness (tg-runtime process)."""

    __tablename__ = "parser_runtime_heartbeats"

    instance_id: Mapped[str] = mapped_column(Text, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    session_state: Mapped[str] = mapped_column(Text, nullable=False)
    last_channel_reload_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    feed_state: Mapped[str | None] = mapped_column(Text)


class SupplierBotRunState(str, enum.Enum):
    pending = "pending"
    running = "running"
    waiting_response = "waiting_response"
    completed = "completed"
    failed = "failed"
    timed_out = "timed_out"
    requires_operator = "requires_operator"
    cancelled = "cancelled"


class SupplierBotActionType(str, enum.Enum):
    send_text = "send_text"
    click_callback = "click_callback"


class SupplierBotActionState(str, enum.Enum):
    intent = "intent"
    sent = "sent"
    unknown = "unknown"
    failed = "failed"


class SupplierBotDeliveryState(str, enum.Enum):
    pending = "pending"
    delivered = "delivered"
    acknowledged = "acknowledged"


supplier_bot_run_state_enum = _pg_enum(SupplierBotRunState, "supplier_bot_run_state")
supplier_bot_action_type_enum = _pg_enum(
    SupplierBotActionType, "supplier_bot_action_type"
)
supplier_bot_action_state_enum = _pg_enum(
    SupplierBotActionState, "supplier_bot_action_state"
)
supplier_bot_delivery_state_enum = _pg_enum(
    SupplierBotDeliveryState, "supplier_bot_delivery_state"
)


class SupplierBotSource(Base):
    __tablename__ = "supplier_bot_sources"
    __table_args__ = (
        CheckConstraint(
            "feed_mode IN ('command_pilot', 'broadcast_feed')",
            name="ck_supplier_bot_source_feed_mode",
        ),
        CheckConstraint(
            "peer_resolve_state IN ('idle', 'pending', 'resolved', 'failed')",
            name="ck_supplier_bot_source_peer_resolve",
        ),
        Index(
            "uq_supplier_bot_sources_supplier_active",
            "backend_supplier_id",
            unique=True,
            postgresql_where=sa_text("archived_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    backend_supplier_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    bot_username: Mapped[str | None] = mapped_column(Text)
    bot_peer_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    scenario_version: Mapped[str] = mapped_column(Text, nullable=False)
    scenario_hash: Mapped[str] = mapped_column(Text, nullable=False)
    scenario_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    consent_ref: Mapped[str] = mapped_column(Text, nullable=False)
    approved_by: Mapped[str] = mapped_column(Text, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    feed_mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="command_pilot", server_default=sa_text("'command_pilot'")
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bot_title: Mapped[str | None] = mapped_column(Text)
    peer_kind: Mapped[str | None] = mapped_column(Text)
    peer_resolve_state: Mapped[str] = mapped_column(
        Text, nullable=False, default="idle", server_default=sa_text("'idle'")
    )
    peer_resolve_error: Mapped[str | None] = mapped_column(Text)
    last_error_code: Mapped[str | None] = mapped_column(Text)
    error_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=sa_text("0")
    )
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot_request_date: Mapped[date | None] = mapped_column(Date)
    snapshot_force: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa_text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class SupplierBotRun(Base):
    __tablename__ = "supplier_bot_runs"
    __table_args__ = (
        Index(
            "uq_supplier_bot_runs_one_active",
            "source_id",
            unique=True,
            postgresql_where=sa_text(
                "state IN ('pending', 'running', 'waiting_response')"
            ),
        ),
        Index(
            "idx_supplier_bot_runs_pickup",
            "state",
            "next_attempt_at",
            "lease_until",
        ),
        Index(
            "uq_supplier_bot_runs_feed_day",
            "source_id",
            "business_date",
            unique=True,
            postgresql_where=sa_text("business_date IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    source_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("supplier_bot_sources.id"), nullable=False
    )
    scenario_hash: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[SupplierBotRunState] = mapped_column(
        supplier_bot_run_state_enum,
        nullable=False,
        server_default=sa_text("'pending'"),
    )
    dry_run: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("false")
    )
    fence: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    step_key: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    baseline_message_id: Mapped[int | None] = mapped_column(BigInteger)
    business_date: Mapped[date | None] = mapped_column(Date)
    error_code: Mapped[str | None] = mapped_column(Text)
    operator_reason: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class SupplierBotEvent(Base):
    __tablename__ = "supplier_bot_events"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "message_id",
            "revision_key",
            name="uq_supplier_bot_event_revision",
        ),
        Index("idx_supplier_bot_events_run", "run_id", "message_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("supplier_bot_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    revision_key: Mapped[str] = mapped_column(Text, nullable=False)
    sender_id: Mapped[int | None] = mapped_column(BigInteger)
    outgoing: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger)
    grouped_id: Mapped[int | None] = mapped_column(BigInteger)
    raw_text: Mapped[str | None] = mapped_column(Text)
    callback_data: Mapped[list[str] | None] = mapped_column(JSONB)
    raw_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )
    message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SupplierBotAction(Base):
    __tablename__ = "supplier_bot_actions"
    __table_args__ = (
        UniqueConstraint("run_id", "step_key", name="uq_supplier_bot_action_step"),
        Index(
            "uq_supplier_bot_actions_one_intent",
            "run_id",
            unique=True,
            postgresql_where=sa_text("state = 'intent'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("supplier_bot_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    step_key: Mapped[str] = mapped_column(Text, nullable=False)
    action_type: Mapped[SupplierBotActionType] = mapped_column(
        supplier_bot_action_type_enum, nullable=False
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    state: Mapped[SupplierBotActionState] = mapped_column(
        supplier_bot_action_state_enum,
        nullable=False,
        server_default=sa_text("'intent'"),
    )
    random_id: Mapped[int | None] = mapped_column(BigInteger)
    sent_message_id: Mapped[int | None] = mapped_column(BigInteger)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    error_code: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class SupplierBotOutbox(Base):
    __tablename__ = "supplier_bot_outbox"
    __table_args__ = (
        UniqueConstraint(
            "source_id", "source_revision", name="uq_supplier_bot_snapshot_revision"
        ),
        CheckConstraint(
            "delivery_state <> 'acknowledged' OR acknowledged_at IS NOT NULL",
            name="ck_supplier_bot_ack_timestamp",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("supplier_bot_sources.id"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("supplier_bot_runs.id"), nullable=False
    )
    source_revision: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    file_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'[]'::jsonb")
    )
    delivery_state: Mapped[SupplierBotDeliveryState] = mapped_column(
        supplier_bot_delivery_state_enum,
        nullable=False,
        server_default=sa_text("'pending'"),
    )
    delivery_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
