"""Atomic, actor-scoped Mini App request submission deduplication."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0038_miniapp_submissions"
down_revision = "0037_client_group_messages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "miniapp_submissions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("actor_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("response_json", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "actor_telegram_id", "idempotency_key", name="uq_miniapp_submission_actor_key"
        ),
    )


def downgrade() -> None:
    op.drop_table("miniapp_submissions")
