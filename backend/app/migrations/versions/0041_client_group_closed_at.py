"""Closed-conversation marker for the Mini App feed (``client_groups.closed_at``)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0041_client_group_closed_at"
down_revision = "0040_client_group_reads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "client_groups",
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("client_groups", "closed_at")
