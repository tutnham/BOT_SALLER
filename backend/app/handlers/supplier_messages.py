"""Legacy RFQ supplier DM handler removed; bind helper stub for admin paths."""

from __future__ import annotations

from typing import Any


async def handle_reply(*_args: Any, **_kwargs: Any) -> str:
    return "ignored"


async def manual_bind_message(*_args: Any, **_kwargs: Any) -> dict[str, str]:
    return {"status": "rfq_removed"}


async def process_bound_supplier_reply(*_args: Any, **_kwargs: Any) -> str:
    return "ignored"