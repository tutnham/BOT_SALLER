"""Дельта прайса и утверждение только последнего pending."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import PriceListDraft
from app.parsers.canonical_sku import bridge_parsed_to_canonical
from app.services.price_service import (
    approve_latest_pending_draft,
    canonical_sku_key,
    format_price_delta,
    lookup_approved_price_list,
)
from tests.conftest import PRICE_PUBLISH_CHAT_ID, MockTelegramClient, price_publish_sent

SKU = canonical_sku_key(
    model="iPhone 15",
    storage="256GB",
    color="Black",
    region=None,
    sim=None,
    strict=True,
)
OTHER = canonical_sku_key(
    model="iPhone 14",
    storage="128GB",
    color="Blue",
    region=None,
    sim=None,
    strict=True,
)


def _item(sku: str, title: str, price: str) -> dict[str, str]:
    return {"sku_key": sku, "title": title, "our_price": price, "currency": "RUB"}


def test_price_delta_changed_new_and_removed() -> None:
    previous = [
        _item(SKU, "iPhone 15", "70000.00"),
        _item(OTHER, "iPhone 14", "50000.00"),
    ]
    current = [
        _item(SKU, "iPhone 15", "71000.00"),
        _item("new-sku", "Pixel", "30000.00"),
    ]
    review = [{"sku_key": SKU, "channel": "@shop", "purchase": "68000"}]
    delta = format_price_delta(current, previous, review)

    assert delta.has_baseline is True
    assert delta.unchanged == 0
    assert "iPhone 15 — было 70 000 ₽ — стало 71 000 ₽ (@shop: закуп 68 000 ₽)" in delta.lines
    assert "Pixel — новая — 30 000 ₽" in delta.lines
    assert "iPhone 14 — снята — было 50 000 ₽" in delta.lines
    assert "Без изменений: 0" in delta.lines


def test_price_delta_zero_and_first_price() -> None:
    same = [_item(SKU, "iPhone 15", "70000.00")]
    unchanged = format_price_delta(same, same, None)
    assert unchanged.unchanged == 1
    assert "Изменений нет." in unchanged.lines

    first = format_price_delta(same, None, None)
    assert first.has_baseline is False
    assert "Первый прайс." in first.lines
    assert "iPhone 15 — 70 000 ₽" in first.lines
    assert "Без изменений" not in first.lines


def _draft(sku: str, price: str, purchase: str) -> PriceListDraft:
    return PriceListDraft(
        items=[_item(sku, "iPhone 15", price)],
        review_sources=[{"sku_key": sku, "purchase": purchase, "channel": "@shop"}],
        status="pending",
    )


@pytest.mark.asyncio
async def test_approve_latest_publishes_one_and_closes_older(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
    seed_employee,
    userbot_price_sends,
) -> None:
    older = _draft(SKU, "100000.00", "90000.00")
    newer = _draft(SKU, "100500.00", "95000.00")
    db_session.add(older)
    await db_session.flush()
    db_session.add(newer)
    await db_session.flush()

    result = await approve_latest_pending_draft(
        db_session,
        employee_id=seed_employee.id,
        approver_telegram_id=seed_employee.telegram_id,
        telegram=mock_telegram,
    )

    assert result.outcome == "approved"
    assert result.draft_id == newer.id
    await db_session.refresh(older)
    await db_session.refresh(newer)
    assert newer.status == "approved"
    assert older.status == "superseded"
    assert len(
        price_publish_sent(
            PRICE_PUBLISH_CHAT_ID,
            mock_telegram=mock_telegram,
            userbot_price_sends=userbot_price_sends,
        )
    ) == 1
    parts = SKU.split("|")
    request_key = bridge_parsed_to_canonical(
        model=parts[0],
        storage=parts[1] or None,
        color=parts[2] or None,
        region=parts[3] or None,
        sim=parts[4] or None,
    )
    assert request_key
    lookup = await lookup_approved_price_list(
        db_session, canonical_sku_key=request_key
    )
    assert lookup.match is not None
    assert lookup.match.draft_id == newer.id
    assert lookup.match.client_price == Decimal("100500.00")


@pytest.mark.asyncio
async def test_approve_latest_keeps_pending_when_delivery_down(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
    seed_employee,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "price_publish_via_outbox", True)
    monkeypatch.setattr(settings, "client_price_inline_delivery", False)
    older = _draft(SKU, "100000.00", "90000.00")
    newer = _draft(SKU, "100500.00", "95000.00")
    db_session.add_all([older, newer])
    await db_session.flush()

    with patch("app.services.heartbeat_service.heartbeat_is_fresh", return_value=False):
        result = await approve_latest_pending_draft(
            db_session,
            employee_id=seed_employee.id,
            telegram=mock_telegram,
        )

    assert result.outcome == "delivery_unavailable"
    await db_session.refresh(older)
    await db_session.refresh(newer)
    assert older.status == "pending"
    assert newer.status == "pending"
