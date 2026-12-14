"""Index parser_posts.edited_at for /posts time filters.

Revision ID: 0013_post_edited_at_index
Revises: 0012_channel_publish
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0013_post_edited_at_index"
down_revision: str | None = "0012_channel_publish"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_parser_posts_edited_at", "parser_posts", ["edited_at"])


def downgrade() -> None:
    op.drop_index("ix_parser_posts_edited_at", table_name="parser_posts")