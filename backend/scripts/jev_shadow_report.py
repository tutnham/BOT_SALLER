"""Shadow evaluation for request SKU binding. Prints measured counts only."""

from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from app.db.models import RequestAiDecision, SupplierAiDecision
from app.db.session import get_session_factory
from app.integrations.jev.prompts import PROVIDER
from app.services.jev_shadow_eval import summarize, summarize_request_bindings


async def _main() -> None:
    factory = get_session_factory()
    async with factory() as session:
        supplier_rows = list(
            (
                await session.execute(
                    select(SupplierAiDecision).where(SupplierAiDecision.provider == PROVIDER)
                )
            ).scalars().all()
        )
        request_rows = list(
            (
                await session.execute(
                    select(RequestAiDecision).where(RequestAiDecision.provider == PROVIDER)
                )
            ).scalars().all()
        )
    print(
        json.dumps(
            {
                "supplier_replies": summarize(supplier_rows),
                "request_sku_binding": summarize_request_bindings(request_rows),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(_main())