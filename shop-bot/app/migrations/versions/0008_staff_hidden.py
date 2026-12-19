"""Staff can hide a showcase card without the next price sync putting it back.

Revision ID: 0008_staff_hidden
Revises: 0007_row_hash
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_staff_hidden"
down_revision: str | None = "0007_row_hash"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "shop_products",
        sa.Column("staff_hidden", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("shop_products", "staff_hidden")
