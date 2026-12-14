"""In-process read-through cache for the latest approved price list snapshot."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PriceListDraft
from app.services.price_service import (
    ApprovedPriceListSnapshot,
    _APPROVED_DRAFT_STATUSES_LOOKUP,
    _fetch_latest_approved_draft,
)

_CHECK_INTERVAL_SECONDS = 5.0
_cached: ApprovedPriceListSnapshot | None = None
_version: datetime | None = None
_last_check_monotonic = 0.0


async def _latest_approved_at(session: AsyncSession) -> datetime | None:
    return await session.scalar(
        select(func.max(PriceListDraft.approved_at)).where(
            PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES_LOOKUP)
        )
    )


async def get_cached_approved_price_list_snapshot(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> ApprovedPriceListSnapshot:
    """Return a process-local snapshot; refreshes when ``approved_at`` max changes."""
    global _cached, _version, _last_check_monotonic
    moment = now or datetime.now(UTC)
    mono = time.monotonic()
    latest = await _latest_approved_at(session)
    if latest is not None and latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    stale = latest != _version or _cached is None
    throttle_elapsed = mono - _last_check_monotonic >= _CHECK_INTERVAL_SECONDS
    if stale or throttle_elapsed:
        _last_check_monotonic = mono
        if stale or _cached is None:
            _version = latest
            draft = await _fetch_latest_approved_draft(session)
            if draft is None or not draft.review_sources:
                _cached = ApprovedPriceListSnapshot.empty()
            else:
                _cached = ApprovedPriceListSnapshot.from_draft(draft, moment)
    return _cached if _cached is not None else ApprovedPriceListSnapshot.empty()


def invalidate_approved_price_list_cache() -> None:
    """Call after approve / new approved draft so the next lookup reloads."""
    global _cached, _version, _last_check_monotonic
    _cached = None
    _version = None
    _last_check_monotonic = 0.0