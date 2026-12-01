"""supplier_bot_inbox: три канала цен ботов поставщиков и provenance.

Канал прайса и бот поставщика — разные источники. Старые строки raw_prices
не меняются, кроме backfill source_kind из уже записанного source.

Revision ID: 0036_supplier_bot_inbox
Revises: 0035_price_publish_channels
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036_supplier_bot_inbox"
down_revision: str | None = "0035_price_publish_channels"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "supplier_bot_source_refs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_key", name="uq_supplier_bot_source_refs_key"),
    )
    op.create_table(
        "supplier_bot_collect_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("callback_data_hash", sa.Text(), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("operator_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_key",
            "message_id",
            "callback_data_hash",
            "business_date",
            name="uq_supplier_bot_collect_button_day",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'collecting', 'done', 'unknown', 'denied', 'cancelled')",
            name="ck_supplier_bot_collect_status",
        ),
    )
    op.create_table(
        "supplier_bot_inbox",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("backend_supplier_id", sa.BigInteger(), nullable=True),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("ingest_channel", sa.Text(), nullable=False),
        sa.Column("source_revision", sa.Text(), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("parts_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("completeness_status", sa.Text(), nullable=False),
        sa.Column("freshness_status", sa.Text(), nullable=False),
        sa.Column("telegram_first_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("telegram_last_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collect_request_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("raw_price_id", sa.BigInteger(), nullable=True),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_key", "source_revision", name="uq_supplier_bot_inbox_revision"
        ),
        sa.CheckConstraint(
            "ingest_channel IN ('feed_snapshot', 'business_update', 'staff_click')",
            name="ck_supplier_bot_inbox_channel",
        ),
        sa.CheckConstraint(
            "completeness_status IN ('complete', 'incomplete', 'ambiguous')",
            name="ck_supplier_bot_inbox_completeness",
        ),
        sa.CheckConstraint(
            "freshness_status IN ('fresh', 'stale', 'unknown')",
            name="ck_supplier_bot_inbox_freshness",
        ),
    )
    op.create_index(
        "ix_supplier_bot_inbox_supplier_day",
        "supplier_bot_inbox",
        ["backend_supplier_id", "business_date"],
    )
    op.create_index(
        "ix_supplier_bot_inbox_channel_ack",
        "supplier_bot_inbox",
        ["ingest_channel", "acked_at"],
    )
    op.create_index(
        "ix_supplier_bot_inbox_collect",
        "supplier_bot_inbox",
        ["collect_request_id"],
    )
    op.create_table(
        "supplier_bot_button_refs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_ref_id", sa.BigInteger(), nullable=False),
        sa.Column("button_hash", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("callback_data", sa.Text(), nullable=False),
        sa.Column("button_text", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_ref_id"], ["supplier_bot_source_refs.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_ref_id",
            "button_hash",
            "business_date",
            name="uq_supplier_bot_button_hash_day",
        ),
    )

    op.add_column("suppliers", sa.Column("bot_source_key", sa.Text(), nullable=True))
    op.add_column("suppliers", sa.Column("bot_peer_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "suppliers",
        sa.Column(
            "bot_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "suppliers", sa.Column("bot_business_connection_id", sa.Text(), nullable=True)
    )
    op.add_column(
        "suppliers",
        sa.Column("bot_last_sync_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "suppliers",
        sa.Column("bot_last_collect_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "uq_suppliers_bot_source_key",
        "suppliers",
        ["bot_source_key"],
        unique=True,
    )

    for _name, column in _raw_price_columns():
        op.add_column("raw_prices", column)
    op.execute(
        sa.text(
            """
            UPDATE raw_prices
            SET source_kind = 'manual_message'
            WHERE source = 'manual_message' AND source_kind IS NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE raw_prices
            SET source_kind = 'channel'
            WHERE source IN ('channel_post', 'channel_last_messages')
              AND source_kind IS NULL
            """
        )
    )
    op.add_column("channel_sku_prices", sa.Column("source_kind", sa.Text(), nullable=True))
    op.add_column("channel_sku_prices", sa.Column("source_key", sa.Text(), nullable=True))


def _raw_price_columns() -> list[tuple[str, sa.Column]]:
    return [
        ("source_kind", sa.Column("source_kind", sa.Text(), nullable=True)),
        ("source_key", sa.Column("source_key", sa.Text(), nullable=True)),
        ("source_revision", sa.Column("source_revision", sa.Text(), nullable=True)),
        ("inbox_id", sa.Column("inbox_id", sa.BigInteger(), nullable=True)),
        (
            "collect_request_id",
            sa.Column("collect_request_id", postgresql.UUID(as_uuid=True), nullable=True),
        ),
        (
            "telegram_message_at",
            sa.Column("telegram_message_at", sa.DateTime(timezone=True), nullable=True),
        ),
        (
            "telegram_edited_at",
            sa.Column("telegram_edited_at", sa.DateTime(timezone=True), nullable=True),
        ),
        ("fetched_at", sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True)),
        (
            "supplier_valid_from",
            sa.Column("supplier_valid_from", sa.DateTime(timezone=True), nullable=True),
        ),
        (
            "supplier_valid_until",
            sa.Column("supplier_valid_until", sa.DateTime(timezone=True), nullable=True),
        ),
        ("freshness_status", sa.Column("freshness_status", sa.Text(), nullable=True)),
    ]


def downgrade() -> None:
    op.drop_column("channel_sku_prices", "source_key")
    op.drop_column("channel_sku_prices", "source_kind")
    for name, _column in reversed(_raw_price_columns()):
        op.drop_column("raw_prices", name)
    op.drop_index("uq_suppliers_bot_source_key", table_name="suppliers")
    op.drop_column("suppliers", "bot_last_collect_at")
    op.drop_column("suppliers", "bot_last_sync_at")
    op.drop_column("suppliers", "bot_business_connection_id")
    op.drop_column("suppliers", "bot_enabled")
    op.drop_column("suppliers", "bot_peer_id")
    op.drop_column("suppliers", "bot_source_key")
    op.drop_table("supplier_bot_button_refs")
    op.drop_index("ix_supplier_bot_inbox_collect", table_name="supplier_bot_inbox")
    op.drop_index("ix_supplier_bot_inbox_channel_ack", table_name="supplier_bot_inbox")
    op.drop_index("ix_supplier_bot_inbox_supplier_day", table_name="supplier_bot_inbox")
    op.drop_table("supplier_bot_inbox")
    op.drop_table("supplier_bot_collect_requests")
    op.drop_table("supplier_bot_source_refs")
