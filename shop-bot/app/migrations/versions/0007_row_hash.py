"""Per-row content hash for differential catalog sync.

Revision ID: 0007_row_hash
Revises: 0006_shop_family_index
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_row_hash"
down_revision: str | None = "0006_shop_family_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("shop_products", sa.Column("row_hash", sa.Text(), nullable=True))
    op.create_index(
        "ix_shop_orders_undelivered",
        "shop_orders",
        ["id"],
        postgresql_where=sa.text(
            "staff_message_id IS NULL OR customer_message_id IS NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_shop_orders_undelivered", table_name="shop_orders")
    op.drop_column("shop_products", "row_hash")