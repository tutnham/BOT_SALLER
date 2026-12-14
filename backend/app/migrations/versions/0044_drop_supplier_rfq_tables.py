"""Drop unused supplier RFQ batch tables (feature removed).

Revision ID: 0044_drop_supplier_rfq_tables
Revises: 0043_hot_indexes
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0044_drop_supplier_rfq_tables"
down_revision: str | None = "0043_hot_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("supplier_rfq_batch_items", if_exists=True)
    op.drop_table("supplier_rfq_batches", if_exists=True)


def downgrade() -> None:
    pass