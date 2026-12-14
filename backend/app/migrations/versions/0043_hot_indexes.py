"""Hot-path indexes for requests, drafts, outbox, and related tables.

Revision ID: 0043_hot_indexes
Revises: 0042_price_list_items
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0043_hot_indexes"
down_revision: str | None = "0042_price_list_items"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    op.create_index(
        "ix_requests_status_sku_price_state",
        "requests",
        ["status", "canonical_sku_key", "price_state"],
    )
    op.create_index("ix_requests_canonical_sku_key", "requests", ["canonical_sku_key"])
    op.create_index("ix_requests_group_chat_id", "requests", ["group_chat_id"])
    draft_index_kwargs: dict = {}
    if bind.dialect.name == "postgresql":
        draft_index_kwargs["postgresql_ops"] = {"approved_at": "DESC NULLS LAST"}
    op.create_index(
        "ix_price_list_drafts_status_approved_at",
        "price_list_drafts",
        ["status", "approved_at"],
        **draft_index_kwargs,
    )
    op.create_index("ix_parsed_items_sku_key", "parsed_items", ["sku_key"])
    op.create_index("ix_quotes_supplier_id", "quotes", ["supplier_id"])
    op.create_index("ix_daily_sku_prices_supplier_id", "daily_sku_prices", ["supplier_id"])
    op.create_index("ix_telegram_outbox_request_id", "telegram_outbox", ["request_id"])
    op.create_index("ix_telegram_outbox_chat_id", "telegram_outbox", ["chat_id"])
    op.create_index("ix_job_runs_job_name_started_at", "job_runs", ["job_name", "started_at"])
    op.create_index(
        "ix_admin_audit_log_actor_telegram_id",
        "admin_audit_log",
        ["actor_telegram_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_admin_audit_log_actor_telegram_id", table_name="admin_audit_log")
    op.drop_index("ix_job_runs_job_name_started_at", table_name="job_runs")
    op.drop_index("ix_telegram_outbox_chat_id", table_name="telegram_outbox")
    op.drop_index("ix_telegram_outbox_request_id", table_name="telegram_outbox")
    op.drop_index("ix_daily_sku_prices_supplier_id", table_name="daily_sku_prices")
    op.drop_index("ix_quotes_supplier_id", table_name="quotes")
    op.drop_index("ix_parsed_items_sku_key", table_name="parsed_items")
    op.drop_index("ix_price_list_drafts_status_approved_at", table_name="price_list_drafts")
    op.drop_index("ix_requests_group_chat_id", table_name="requests")
    op.drop_index("ix_requests_canonical_sku_key", table_name="requests")
    op.drop_index("ix_requests_status_sku_price_state", table_name="requests")