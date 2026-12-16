"""Block F ops preflight: schema, RFQ tables, retention audit, parse_cache kinds.

Usage (from backend/, with DATABASE_URL in env):
    python -m scripts.block_f_preflight
Exit 0 when checks pass; 1 when action required.
"""

from __future__ import annotations

import asyncio
import json

from sqlalchemy import func, select, text

from app.config import get_settings
from app.db.models import AdminAuditLog, ParseCache
from app.db.revision import EXPECTED_ALEMBIC_REVISION
from app.db.session import get_session_factory
from app.services.retention_policy import retention_live_deletes_enabled

_RFQ_TABLES = ("supplier_rfq_batches", "supplier_rfq_batch_items")


async def _main() -> int:
    settings = get_settings()
    factory = get_session_factory()
    issues: list[str] = []
    async with factory() as session:
        dialect = session.get_bind().dialect.name
        if dialect != "postgresql":
            print(
                json.dumps(
                    {
                        "dialect": dialect,
                        "issues": [f"PostgreSQL required; got {dialect}"],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

        revision = (
            await session.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar_one_or_none()
        if revision != EXPECTED_ALEMBIC_REVISION:
            issues.append(
                f"alembic head mismatch: db={revision!r} expected={EXPECTED_ALEMBIC_REVISION!r}"
            )

        for name in _RFQ_TABLES:
            exists = (
                await session.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_name = :t"
                    ),
                    {"t": name},
                )
            ).scalar_one_or_none()
            if exists is not None:
                issues.append(f"RFQ table still present: {name}")

        cache_kinds = (
            await session.execute(
                select(ParseCache.kind, func.count()).group_by(ParseCache.kind).order_by(ParseCache.kind)
            )
        ).all()
        audit = (
            await session.execute(
                select(AdminAuditLog)
                .where(AdminAuditLog.action == "retention_run")
                .order_by(AdminAuditLog.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    payload: dict[str, object] = {
        "alembic_revision": revision,
        "expected_revision": EXPECTED_ALEMBIC_REVISION,
        "scheduler_enabled": settings.scheduler_enabled,
        "retention_dry_run": settings.retention_dry_run,
        "retention_live_deletes": retention_live_deletes_enabled(settings),
        "parse_cache_kinds": {str(k): int(v) for k, v in cache_kinds},
        "issues": issues,
    }
    if audit is not None and isinstance(audit.new_state, dict):
        payload["last_retention_run"] = {
            "at": audit.created_at.isoformat(),
            "new_state": audit.new_state,
        }
    else:
        payload["last_retention_run"] = None
        payload["warn"] = "no retention_run in admin_audit_log yet (wait for 03:30 TZ cron)"

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))