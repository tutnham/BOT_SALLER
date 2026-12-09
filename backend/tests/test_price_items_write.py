"""Новый черновик пишет строки каталога, повтор того же прайса — нет."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PriceListItem
from app.services.markup_service import invalidate_markup_rules_cache, load_rules
from app.services.price_service import IngestStats, _draft_or_alert, build_draft_items
from tests.conftest import MockTelegramClient


@pytest.mark.asyncio
async def test_new_draft_writes_items_and_reuse_does_not(
    db_session: AsyncSession,
    seed_markup_rules,
) -> None:
    invalidate_markup_rules_cache()
    rules = await load_rules(db_session)
    aggregated = [
        {
            "sku_key": "iphone-256",
            "model": "iPhone 15",
            "storage": "256GB",
            "color": "Black",
            "region": None,
            "sim": None,
            "min_price": Decimal("70000"),
            "currency": "RUB",
        },
        {
            "sku_key": "iphone-128",
            "model": "iPhone 15",
            "storage": "128GB",
            "color": "Blue",
            "region": None,
            "sim": None,
            "min_price": Decimal("65000"),
            "currency": "RUB",
        },
    ]
    draft_items = build_draft_items(aggregated, rules, Decimal("500"))
    assert len(draft_items) == 2
    telegram = MockTelegramClient()
    stats = IngestStats(raw_new=0, degraded=0, channels_checked=1, posts_seen=2)

    first = await _draft_or_alert(
        db_session,
        telegram,
        result={"status": "ok", "draft_id": None},
        stats=stats,
        draft_items=draft_items,
        review_sources=[],
        aggregated_items=2,
        unparsed_raw=0,
        low_confidence=0,
        aggregated=aggregated,
    )
    rows = list((await db_session.scalars(select(PriceListItem))).all())
    assert first["reused"] is False
    assert len(rows) == 2
    assert {row.generation for row in rows} == {"15"}
    assert {row.storage for row in rows} == {"128GB", "256GB"}
    assert {row.family for row in rows} == {"iphone"}
    assert all(row.price > 0 for row in rows)

    second = await _draft_or_alert(
        db_session,
        telegram,
        result={"status": "ok", "draft_id": None},
        stats=stats,
        draft_items=draft_items,
        review_sources=[],
        aggregated_items=2,
        unparsed_raw=0,
        low_confidence=0,
        aggregated=aggregated,
    )
    count = await db_session.scalar(select(func.count()).select_from(PriceListItem))
    assert second["reused"] is True
    assert count == 2
