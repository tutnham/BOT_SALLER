"""Уникальность поставщика только среди неархивных ботов.

Revision ID: 0011_supplier_bot_active_supplier
Revises: 0010_supplier_bot_feed
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_supplier_bot_active_supplier"
down_revision: str | None = "0010_supplier_bot_feed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # alembic_version.version_num создан как varchar(32). Имя этой ревизии длиннее.
    op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(255)")
    op.drop_constraint(
        "supplier_bot_sources_backend_supplier_id_key",
        "supplier_bot_sources",
        type_="unique",
    )
    op.create_index(
        "uq_supplier_bot_sources_supplier_active",
        "supplier_bot_sources",
        ["backend_supplier_id"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_supplier_bot_sources_supplier_active",
        table_name="supplier_bot_sources",
    )
    op.create_unique_constraint(
        "supplier_bot_sources_backend_supplier_id_key",
        "supplier_bot_sources",
        ["backend_supplier_id"],
    )
