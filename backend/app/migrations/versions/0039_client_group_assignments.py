"""Explicit employee access to client conversations."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0039_client_group_assignments"
down_revision = "0038_miniapp_submissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_group_assignments",
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("client_group_id", sa.BigInteger(), sa.ForeignKey("client_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute(sa.text("""
        INSERT INTO client_group_assignments (employee_id, client_group_id)
        SELECT DISTINCT r.employee_id, g.id
        FROM requests r
        JOIN client_groups g ON g.chat_id = r.group_chat_id
        JOIN employees e ON e.id = r.employee_id
        ON CONFLICT DO NOTHING
    """))


def downgrade() -> None:
    op.drop_table("client_group_assignments")
