"""Drop unused parser_ai_results (no writer in MVP).

Revision ID: 0014_drop_parser_ai_results
Revises: 0013_post_edited_at_index
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0014_drop_parser_ai_results"
down_revision: str | None = "0013_post_edited_at_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("idx_parser_ai_results_post", table_name="parser_ai_results", if_exists=True)
    op.drop_table("parser_ai_results", if_exists=True)


def downgrade() -> None:
    # Irreversible: parser_ai_results had no writers before this drop; historical rows are gone.
    pass