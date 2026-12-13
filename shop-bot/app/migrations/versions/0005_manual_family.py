"""Категория в черновике ручного товара.

Revision ID: 0005_manual_family
Revises: 0004_customer_order_card
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_manual_family"
down_revision: str | None = "0004_customer_order_card"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "shop_manual_drafts",
        sa.Column("family", sa.Text(), server_default="", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("shop_manual_drafts", "family")
