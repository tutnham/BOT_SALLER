"""Index shop_products.family for catalog filters.

Revision ID: 0006_shop_family_index
Revises: 0005_manual_family
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006_shop_family_index"
down_revision: str | None = "0005_manual_family"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_shop_products_family", "shop_products", ["family"])


def downgrade() -> None:
    op.drop_index("ix_shop_products_family", table_name="shop_products")