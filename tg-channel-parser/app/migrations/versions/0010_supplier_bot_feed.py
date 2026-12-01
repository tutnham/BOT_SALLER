"""Passive supplier-bot broadcast feed.

Revision ID: 0010_supplier_bot_feed
Revises: 0009_supplier_bot_pilot
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_supplier_bot_feed"
down_revision: str | None = "0009_supplier_bot_pilot"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "supplier_bot_sources",
        sa.Column(
            "feed_mode",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'command_pilot'"),
        ),
    )
    op.add_column(
        "supplier_bot_sources",
        sa.Column("archived_at", sa.DateTime(timezone=True)),
    )
    op.add_column("supplier_bot_sources", sa.Column("bot_title", sa.Text()))
    op.add_column("supplier_bot_sources", sa.Column("peer_kind", sa.Text()))
    op.add_column(
        "supplier_bot_sources",
        sa.Column(
            "peer_resolve_state",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'idle'"),
        ),
    )
    op.add_column("supplier_bot_sources", sa.Column("peer_resolve_error", sa.Text()))
    op.add_column("supplier_bot_sources", sa.Column("last_error_code", sa.Text()))
    op.add_column(
        "supplier_bot_sources",
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "supplier_bot_sources",
        sa.Column("last_error_at", sa.DateTime(timezone=True)),
    )
    op.add_column("supplier_bot_sources", sa.Column("snapshot_request_date", sa.Date()))
    op.add_column(
        "supplier_bot_sources",
        sa.Column(
            "snapshot_force",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_check_constraint(
        "ck_supplier_bot_source_feed_mode",
        "supplier_bot_sources",
        "feed_mode IN ('command_pilot', 'broadcast_feed')",
    )
    op.create_check_constraint(
        "ck_supplier_bot_source_peer_resolve",
        "supplier_bot_sources",
        "peer_resolve_state IN ('idle', 'pending', 'resolved', 'failed')",
    )
    op.add_column("supplier_bot_runs", sa.Column("business_date", sa.Date()))
    op.create_index(
        "uq_supplier_bot_runs_feed_day",
        "supplier_bot_runs",
        ["source_id", "business_date"],
        unique=True,
        postgresql_where=sa.text("business_date IS NOT NULL"),
    )
    op.add_column(
        "parser_runtime_heartbeats",
        sa.Column("feed_state", sa.Text()),
    )


def downgrade() -> None:
    op.drop_column("parser_runtime_heartbeats", "feed_state")
    op.drop_index("uq_supplier_bot_runs_feed_day", table_name="supplier_bot_runs")
    op.drop_column("supplier_bot_runs", "business_date")
    op.drop_constraint(
        "ck_supplier_bot_source_peer_resolve",
        "supplier_bot_sources",
        type_="check",
    )
    op.drop_constraint(
        "ck_supplier_bot_source_feed_mode",
        "supplier_bot_sources",
        type_="check",
    )
    op.drop_column("supplier_bot_sources", "snapshot_force")
    op.drop_column("supplier_bot_sources", "snapshot_request_date")
    op.drop_column("supplier_bot_sources", "last_error_at")
    op.drop_column("supplier_bot_sources", "error_count")
    op.drop_column("supplier_bot_sources", "last_error_code")
    op.drop_column("supplier_bot_sources", "peer_resolve_error")
    op.drop_column("supplier_bot_sources", "peer_resolve_state")
    op.drop_column("supplier_bot_sources", "peer_kind")
    op.drop_column("supplier_bot_sources", "bot_title")
    op.drop_column("supplier_bot_sources", "archived_at")
    op.drop_column("supplier_bot_sources", "feed_mode")
