"""request_ai_decisions: Jev SKU binding audit for client request lines.

Revision ID: 0045_request_ai_decisions
Revises: 0044_drop_supplier_rfq_tables
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045_request_ai_decisions"
down_revision: str | None = "0044_drop_supplier_rfq_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "request_ai_decisions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.BigInteger(), nullable=True),
        sa.Column("source_line", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("candidate_set_hash", sa.Text(), nullable=False),
        sa.Column(
            "shadow_mode",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("price_request_probability", sa.Numeric(6, 4), nullable=True),
        sa.Column("chosen_sku_key", sa.Text(), nullable=True),
        sa.Column("binding_confidence", sa.Numeric(6, 4), nullable=True),
        sa.Column("recommended_action", sa.Text(), nullable=False),
        sa.Column("actual_action", sa.Text(), nullable=False),
        sa.Column("reason_code", sa.Text(), nullable=False),
        sa.Column("heuristic_top_sku", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["request_id"], ["requests.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_request_ai_decisions_request",
        "request_ai_decisions",
        ["request_id"],
    )
    op.create_index(
        "ix_request_ai_decisions_provider_created",
        "request_ai_decisions",
        ["provider", "created_at"],
    )
    op.create_index(
        "ix_request_ai_decisions_shadow_action",
        "request_ai_decisions",
        ["shadow_mode", "actual_action"],
    )


def downgrade() -> None:
    op.drop_index("ix_request_ai_decisions_shadow_action", table_name="request_ai_decisions")
    op.drop_index(
        "ix_request_ai_decisions_provider_created", table_name="request_ai_decisions"
    )
    op.drop_index("ix_request_ai_decisions_request", table_name="request_ai_decisions")
    op.drop_table("request_ai_decisions")