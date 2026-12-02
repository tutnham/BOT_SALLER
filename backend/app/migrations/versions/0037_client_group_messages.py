"""client_group_messages: транскрипт клиентских бесед для мини-аппа.

Обычные сообщения в клиентской группе роутер deliberately выбрасывает
(``_route_message`` → "ignored"), а ``messages_in``/``messages_out`` их принять
не могут: там ``supplier_id`` NOT NULL. Отдельная таблица — единственный способ
показать в CRM реальный тред, не трогая аудит поставщикских отправок.

``dedupe_key`` даёт идемпотентность исходящего ответа сотрудника, частичный
уникальный индекс по ``(chat_id, tg_message_id)`` — идемпотентность входящего
при повторной доставке вебхука.

Revision ID: 0037_client_group_messages
Revises: 0036_supplier_bot_inbox
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037_client_group_messages"
down_revision: str | None = "0036_supplier_bot_inbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "client_group_messages",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("client_group_id", sa.BigInteger(), nullable=True),
        sa.Column("tg_message_id", sa.BigInteger(), nullable=True),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("from_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("actor_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "direction IN ('inbound', 'outbound')",
            name="ck_client_group_messages_direction",
        ),
    )
    op.create_index(
        "uq_client_group_messages_tg_msg",
        "client_group_messages",
        ["chat_id", "tg_message_id"],
        unique=True,
        postgresql_where=sa.text("tg_message_id IS NOT NULL"),
    )
    op.create_index(
        "uq_client_group_messages_dedupe",
        "client_group_messages",
        ["dedupe_key"],
        unique=True,
        postgresql_where=sa.text("dedupe_key IS NOT NULL"),
    )
    op.create_index(
        "ix_client_group_messages_chat_id",
        "client_group_messages",
        ["chat_id", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_client_group_messages_chat_id", table_name="client_group_messages")
    op.drop_index("uq_client_group_messages_dedupe", table_name="client_group_messages")
    op.drop_index("uq_client_group_messages_tg_msg", table_name="client_group_messages")
    op.drop_table("client_group_messages")
