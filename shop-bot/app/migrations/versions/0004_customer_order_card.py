"""Карточка заказа в чат заказчика.

Revision ID: 0004_customer_order_card
Revises: 0003_color_photos
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_customer_order_card"
down_revision: str | None = "0003_color_photos"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("shop_orders", sa.Column("customer_message_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("shop_orders", "customer_message_id")
