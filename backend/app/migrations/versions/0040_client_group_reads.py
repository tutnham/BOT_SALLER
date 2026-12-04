"""Personal read markers for client conversations (Mini App unread badge)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0040_client_group_reads"
down_revision = "0039_client_group_assignments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_group_reads",
        sa.Column("actor_telegram_id", sa.BigInteger(), primary_key=True),
        sa.Column("chat_id", sa.BigInteger(), primary_key=True),
        sa.Column("last_read_message_id", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("client_group_reads")
