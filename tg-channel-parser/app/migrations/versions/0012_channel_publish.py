"""Публикация прайса от MTProto-аккаунта: тип задачи и поля результата.

Revision ID: 0012_channel_publish
Revises: 0011_supplier_bot_active_supplier
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_channel_publish"
down_revision: str | None = "0011_supplier_bot_active_supplier"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE parser_task_type ADD VALUE IF NOT EXISTS 'channel_publish'")
    op.add_column("parser_tasks", sa.Column("target_ref", sa.Text(), nullable=True))
    op.add_column("parser_tasks", sa.Column("payload_text", sa.Text(), nullable=True))
    op.add_column("parser_tasks", sa.Column("dedupe_key", sa.Text(), nullable=True))
    op.add_column("parser_tasks", sa.Column("result_chat_id", sa.BigInteger(), nullable=True))
    op.add_column("parser_tasks", sa.Column("result_title", sa.Text(), nullable=True))
    op.add_column("parser_tasks", sa.Column("result_message_id", sa.BigInteger(), nullable=True))
    op.create_index(
        "uq_parser_tasks_dedupe_key",
        "parser_tasks",
        ["dedupe_key"],
        unique=True,
        postgresql_where=sa.text("dedupe_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_parser_tasks_dedupe_key", table_name="parser_tasks")
    op.drop_column("parser_tasks", "result_message_id")
    op.drop_column("parser_tasks", "result_title")
    op.drop_column("parser_tasks", "result_chat_id")
    op.drop_column("parser_tasks", "dedupe_key")
    op.drop_column("parser_tasks", "payload_text")
    op.drop_column("parser_tasks", "target_ref")
