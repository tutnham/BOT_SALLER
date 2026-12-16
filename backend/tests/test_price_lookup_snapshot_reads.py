"""Стоимость повторного lookup: один снимок прайса на пакет."""

from __future__ import annotations

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PriceListDraft
from app.services.price_service import (
    _fetch_latest_approved_draft,
    load_approved_price_list_snapshot,
    lookup_approved_price_list,
)
from tests.test_price_list_instant_answer import _approved_draft
from tests.test_channel_sku_price_projection import KEY_15


@pytest.fixture(autouse=True)
async def _isolate_drafts(db_session: AsyncSession) -> None:
    from app.services.approved_price_list_cache import invalidate_approved_price_list_cache

    invalidate_approved_price_list_cache()
    await db_session.execute(delete(PriceListDraft))
    await db_session.flush()
    invalidate_approved_price_list_cache()


@pytest.mark.asyncio
async def test_repeated_lookup_without_snapshot_refetches_draft(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _approved_draft(db_session)
    calls = {"n": 0}
    original = _fetch_latest_approved_draft

    async def counting_fetch(session: AsyncSession):
        calls["n"] += 1
        return await original(session)

    monkeypatch.setattr(
        "app.services.approved_price_list_cache._fetch_latest_approved_draft",
        counting_fetch,
    )
    for _ in range(20):
        await lookup_approved_price_list(
            db_session, canonical_sku_key=KEY_15 or ""
        )
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_snapshot_serves_batch_with_one_draft_fetch(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _approved_draft(db_session)
    calls = {"n": 0}
    original = _fetch_latest_approved_draft

    async def counting_fetch(session: AsyncSession):
        calls["n"] += 1
        return await original(session)

    monkeypatch.setattr(
        "app.services.approved_price_list_cache._fetch_latest_approved_draft",
        counting_fetch,
    )
    snapshot = await load_approved_price_list_snapshot(db_session)
    assert calls["n"] == 1
    keys = [KEY_15] * 20
    for key in keys:
        result = await lookup_approved_price_list(
            db_session, canonical_sku_key=key, snapshot=snapshot
        )
        assert result.match is not None
    assert calls["n"] == 1