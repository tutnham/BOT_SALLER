"""price_list_items: одна строка прайса — одна позиция каталога.

JSON ``price_list_drafts.items`` остаётся публичным снимком. Таблица нужна дереву
кнопок (поколение, модель, память, цвет, страна). Иерархия разобранных строк
дублируется nullable-колонками ``parsed_items``.

Revision ID: 0042_price_list_items
Revises: 0041_client_group_closed_at
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa
from alembic import op

revision: str = "0042_price_list_items"
down_revision: str | None = "0041_client_group_closed_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in ("brand", "family", "generation", "variant"):
        op.add_column("parsed_items", sa.Column(column, sa.Text(), nullable=True))
    op.create_table(
        "price_list_items",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("draft_id", sa.BigInteger(), nullable=False),
        sa.Column("brand", sa.Text(), server_default="", nullable=False),
        sa.Column("family", sa.Text(), server_default="", nullable=False),
        sa.Column("generation", sa.Text(), server_default="", nullable=False),
        sa.Column("variant", sa.Text(), server_default="", nullable=False),
        sa.Column("storage", sa.Text(), server_default="", nullable=False),
        sa.Column("color", sa.Text(), server_default="", nullable=False),
        sa.Column("region", sa.Text(), server_default="", nullable=False),
        sa.Column("sim", sa.Text(), server_default="", nullable=False),
        sa.Column("title", sa.Text(), server_default="", nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.Text(), server_default="RUB", nullable=False),
        sa.Column("sku_key", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["draft_id"], ["price_list_drafts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "draft_id",
            "brand",
            "family",
            "generation",
            "variant",
            "storage",
            "color",
            "region",
            "sim",
            "sku_key",
            name="uq_price_list_items_position",
        ),
    )
    op.create_index(
        "ix_price_list_items_tree",
        "price_list_items",
        ["draft_id", "family", "generation"],
    )
    _backfill_latest_approved()


def _backfill_latest_approved() -> None:
    conn = op.get_bind()
    row = conn.execute(
        sa.text(
            """
            SELECT id, items
            FROM price_list_drafts
            WHERE status IN ('approved', 'approved_partial', 'approved_queued')
            ORDER BY approved_at DESC NULLS LAST, id DESC
            LIMIT 1
            """
        )
    ).mappings().first()
    if row is None:
        return
    items = row["items"] or []
    if isinstance(items, str):
        import json

        items = json.loads(items)
    if not isinstance(items, list):
        return
    from app.parsers.product_normalizer import fields_from_title

    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            price = Decimal(str(item["our_price"]))
        except (KeyError, InvalidOperation):
            continue
        fields = fields_from_title(str(item.get("title") or ""))
        conn.execute(
            sa.text(
                """
                INSERT INTO price_list_items (
                    draft_id, brand, family, generation, variant, storage, color,
                    region, sim, title, price, currency, sku_key
                ) VALUES (
                    :draft_id, :brand, :family, :generation, :variant, :storage, :color,
                    :region, :sim, :title, :price, :currency, :sku_key
                )
                ON CONFLICT ON CONSTRAINT uq_price_list_items_position DO NOTHING
                """
            ),
            {
                "draft_id": row["id"],
                "price": price,
                "currency": str(item.get("currency") or "RUB"),
                "sku_key": str(item.get("sku_key") or ""),
                "title": str(item.get("title") or ""),
                **fields,
            },
        )


def downgrade() -> None:
    op.drop_index("ix_price_list_items_tree", table_name="price_list_items")
    op.drop_table("price_list_items")
    for column in ("variant", "generation", "family", "brand"):
        op.drop_column("parsed_items", column)
