"""Ключ заказа на пользователя, хеш прайса, дедуп update_id.

Revision ID: 0002_shop_guards
Revises: 0001_shop_tables
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_shop_guards"
down_revision: str | None = "0001_shop_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("shop_sync_state", sa.Column("last_price_hash", sa.Text(), nullable=True))
    op.drop_constraint("uq_shop_orders_idempotency_key", "shop_orders", type_="unique")
    op.create_unique_constraint(
        "uq_shop_orders_tg_idempotency", "shop_orders", ["tg_id", "idempotency_key"]
    )
    op.create_table(
        "shop_updates",
        sa.Column("update_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("update_id"),
    )


def downgrade() -> None:
    op.drop_table("shop_updates")
    op.drop_constraint("uq_shop_orders_tg_idempotency", "shop_orders", type_="unique")
    op.create_unique_constraint("uq_shop_orders_idempotency_key", "shop_orders", ["idempotency_key"])
    op.drop_column("shop_sync_state", "last_price_hash")
