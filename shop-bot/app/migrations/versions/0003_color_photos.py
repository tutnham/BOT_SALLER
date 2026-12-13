"""Фото по цветам и черновик ручного товара.

Revision ID: 0003_color_photos
Revises: 0002_shop_guards
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_color_photos"
down_revision: str | None = "0002_shop_guards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_json = postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.add_column(
        "shop_products",
        sa.Column("color_images", _json, server_default=sa.text("'{}'"), nullable=False),
    )
    op.add_column("shop_products", sa.Column("awaiting_photo_color", sa.Text(), nullable=True))
    op.create_table(
        "shop_manual_drafts",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), server_default="", nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("shop_manual_drafts")
    op.drop_column("shop_products", "awaiting_photo_color")
    op.drop_column("shop_products", "color_images")
