"""Durable supplier-bot pilot state.

Revision ID: 0009_supplier_bot_pilot
Revises: 0008_task_history_limit
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_supplier_bot_pilot"
down_revision: str | None = "0008_task_history_limit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


RUN_STATE = postgresql.ENUM(
    "pending",
    "running",
    "waiting_response",
    "completed",
    "failed",
    "timed_out",
    "requires_operator",
    "cancelled",
    name="supplier_bot_run_state",
    create_type=False,
)
ACTION_TYPE = postgresql.ENUM(
    "send_text",
    "click_callback",
    name="supplier_bot_action_type",
    create_type=False,
)
ACTION_STATE = postgresql.ENUM(
    "intent",
    "sent",
    "unknown",
    "failed",
    name="supplier_bot_action_state",
    create_type=False,
)
DELIVERY_STATE = postgresql.ENUM(
    "pending",
    "delivered",
    "acknowledged",
    name="supplier_bot_delivery_state",
    create_type=False,
)


def upgrade() -> None:
    RUN_STATE.create(op.get_bind(), checkfirst=True)
    ACTION_TYPE.create(op.get_bind(), checkfirst=True)
    ACTION_STATE.create(op.get_bind(), checkfirst=True)
    DELIVERY_STATE.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "supplier_bot_sources",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("source_key", sa.Text(), nullable=False, unique=True),
        sa.Column("backend_supplier_id", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("bot_username", sa.Text()),
        sa.Column("bot_peer_id", sa.BigInteger(), unique=True),
        sa.Column("scenario_version", sa.Text(), nullable=False),
        sa.Column("scenario_hash", sa.Text(), nullable=False),
        sa.Column("scenario_json", postgresql.JSONB(), nullable=False),
        sa.Column("consent_ref", sa.Text(), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "supplier_bot_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("source_id", sa.BigInteger(), sa.ForeignKey("supplier_bot_sources.id"), nullable=False),
        sa.Column("scenario_hash", sa.Text(), nullable=False),
        sa.Column("state", RUN_STATE, nullable=False, server_default="pending"),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("fence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("step_key", sa.Text()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("baseline_message_id", sa.BigInteger()),
        sa.Column("error_code", sa.Text()),
        sa.Column("operator_reason", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "uq_supplier_bot_runs_one_active",
        "supplier_bot_runs",
        ["source_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('pending', 'running', 'waiting_response')"),
    )
    op.create_index(
        "idx_supplier_bot_runs_pickup",
        "supplier_bot_runs",
        ["state", "next_attempt_at", "lease_until"],
    )
    op.create_table(
        "supplier_bot_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("supplier_bot_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("revision_key", sa.Text(), nullable=False),
        sa.Column("sender_id", sa.BigInteger()),
        sa.Column("outgoing", sa.Boolean(), nullable=False),
        sa.Column("reply_to_message_id", sa.BigInteger()),
        sa.Column("grouped_id", sa.BigInteger()),
        sa.Column("raw_text", sa.Text()),
        sa.Column("callback_data", postgresql.JSONB()),
        sa.Column("raw_metadata", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("edited_at", sa.DateTime(timezone=True)),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_id", "message_id", "revision_key", name="uq_supplier_bot_event_revision"),
    )
    op.create_index(
        "idx_supplier_bot_events_run", "supplier_bot_events", ["run_id", "message_id"]
    )
    op.create_table(
        "supplier_bot_actions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("supplier_bot_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step_key", sa.Text(), nullable=False),
        sa.Column("action_type", ACTION_TYPE, nullable=False),
        sa.Column("payload_json", postgresql.JSONB(), nullable=False),
        sa.Column("state", ACTION_STATE, nullable=False, server_default="intent"),
        sa.Column("random_id", sa.BigInteger()),
        sa.Column("sent_message_id", sa.BigInteger()),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.Text()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "step_key", name="uq_supplier_bot_action_step"),
    )
    op.create_index(
        "uq_supplier_bot_actions_one_intent",
        "supplier_bot_actions",
        ["run_id"],
        unique=True,
        postgresql_where=sa.text("state = 'intent'"),
    )
    op.create_table(
        "supplier_bot_outbox",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("source_id", sa.BigInteger(), sa.ForeignKey("supplier_bot_sources.id"), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("supplier_bot_runs.id"), nullable=False),
        sa.Column("source_revision", sa.Text(), nullable=False),
        sa.Column("snapshot_json", postgresql.JSONB(), nullable=False),
        sa.Column("file_refs", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("delivery_state", DELIVERY_STATE, nullable=False, server_default="pending"),
        sa.Column("delivery_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("source_id", "source_revision", name="uq_supplier_bot_snapshot_revision"),
        sa.CheckConstraint(
            "delivery_state <> 'acknowledged' OR acknowledged_at IS NOT NULL",
            name="ck_supplier_bot_ack_timestamp",
        ),
    )


def downgrade() -> None:
    op.drop_table("supplier_bot_outbox")
    op.drop_table("supplier_bot_actions")
    op.drop_table("supplier_bot_events")
    op.drop_table("supplier_bot_runs")
    op.drop_table("supplier_bot_sources")
    DELIVERY_STATE.drop(op.get_bind(), checkfirst=True)
    ACTION_STATE.drop(op.get_bind(), checkfirst=True)
    ACTION_TYPE.drop(op.get_bind(), checkfirst=True)
    RUN_STATE.drop(op.get_bind(), checkfirst=True)
