"""Резерв парсинга без LLM: regex_fallback, счётчики и алерт (план 2b)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import ParsedItem, PriceListDraft
from app.llm.client import LLMProviderError, set_llm_client
from app.services.parser_client import ParserPost
from app.services.parser_diagnostics import price_sanity_counts
from app.services.price_service import (
    ParseStats,
    aggregate_today,
    build_draft_items,
    build_morning_price,
    build_review_sources,
    format_review_sources_lines,
    insert_raw_price,
    parse_pending_raw_prices,
    remind_unapproved_price_draft,
    report_parse_fallback,
)


@pytest.fixture
def llm_stub(mock_llm):
    """mock_llm сам не регистрируется: без этого get_llm_client вернёт реальный клиент."""
    set_llm_client(mock_llm)
    yield mock_llm
    set_llm_client(None)


async def _seed_raw(db_session: AsyncSession, supplier_id: int, text: str) -> None:
    await insert_raw_price(
        db_session,
        supplier_id=supplier_id,
        text=text,
        source="manual_message",
    )
    await db_session.flush()


@pytest.mark.asyncio
async def test_llm_failure_falls_back_to_regex(
    db_session: AsyncSession,
    llm_stub,
    seed_suppliers: list,
) -> None:
    await _seed_raw(db_session, seed_suppliers[0].id, "iPhone 15 256GB Black 70000")
    llm_stub.raise_price = LLMProviderError("provider down")

    stats = await parse_pending_raw_prices(db_session)

    assert stats.inserted == 1
    assert stats.llm_empty_with_tokens == 1
    assert stats.regex_fallback_rows == 1
    item = (await db_session.scalars(select(ParsedItem))).one()
    assert item.condition.startswith("regex_fallback")
    assert item.price == Decimal("70000")
    assert item.sku_key == "iphone 15|256GB|black||"


@pytest.mark.asyncio
async def test_llm_empty_items_falls_back_to_regex(
    db_session: AsyncSession,
    llm_stub,
    seed_suppliers: list,
) -> None:
    await _seed_raw(db_session, seed_suppliers[0].id, "17 pro 256 blue eSIM 98")
    llm_stub.price_result = {"items": []}

    stats = await parse_pending_raw_prices(db_session)

    assert stats.inserted == 1
    assert stats.llm_empty_with_tokens == 1
    item = (await db_session.scalars(select(ParsedItem))).one()
    assert item.price == Decimal("98000")
    assert item.condition.startswith("regex_fallback")


@pytest.mark.asyncio
async def test_text_without_prices_stays_unparsed(
    db_session: AsyncSession,
    llm_stub,
    seed_suppliers: list,
) -> None:
    await _seed_raw(db_session, seed_suppliers[0].id, "привет как дела")
    llm_stub.price_result = {"items": []}

    stats = await parse_pending_raw_prices(db_session)

    assert stats == ParseStats(inserted=0, llm_empty_with_tokens=0, regex_fallback_rows=0)
    items = (await db_session.scalars(select(ParsedItem))).all()
    assert items == []


@pytest.mark.asyncio
async def test_llm_success_not_tagged_as_fallback(
    db_session: AsyncSession,
    llm_stub,
    seed_suppliers: list,
) -> None:
    await _seed_raw(db_session, seed_suppliers[0].id, "iPhone 15 256GB Black 70000")
    llm_stub.price_result = {
        "items": [
            {
                "model": "iPhone 15",
                "storage": "256GB",
                "color": "Black",
                "price": 70000,
                "currency": "RUB",
                "confidence": 0.95,
            }
        ]
    }

    stats = await parse_pending_raw_prices(db_session)

    assert stats == ParseStats(inserted=1, llm_empty_with_tokens=0, regex_fallback_rows=0)
    item = (await db_session.scalars(select(ParsedItem))).one()
    assert not (item.condition or "").startswith("regex_fallback")


@pytest.mark.asyncio
async def test_fallback_row_aggregates_with_regex_flag(
    db_session: AsyncSession,
    llm_stub,
    seed_suppliers: list,
    seed_markup_rules: list,
) -> None:
    await _seed_raw(db_session, seed_suppliers[0].id, "iPhone 15 256GB Black 70000")
    llm_stub.raise_price = LLMProviderError("provider down")
    await parse_pending_raw_prices(db_session)

    aggregated = await aggregate_today(db_session)
    assert len(aggregated) == 1
    assert aggregated[0]["regex_fallback"] is True

    rules = seed_markup_rules
    draft_items = build_draft_items(
        aggregated, rules, get_settings().default_markup
    )
    review = build_review_sources(aggregated, draft_items)
    assert review[0]["source"] == "regex"
    lines = format_review_sources_lines(review)
    assert "⚠ без LLM" in lines


@pytest.mark.asyncio
async def test_report_parse_fallback_counts_without_chat_alert(
    db_session: AsyncSession,
    mock_telegram,
) -> None:
    stats = ParseStats(inserted=2, llm_empty_with_tokens=3, regex_fallback_rows=2)

    await report_parse_fallback(db_session, stats)

    assert mock_telegram.sent == []
    counts = await price_sanity_counts(db_session)
    assert counts["llm_skipped_price_like_posts"] == 3
    assert counts["regex_fallback_rows"] == 2

    await report_parse_fallback(db_session, stats)
    assert mock_telegram.sent == []
    counts = await price_sanity_counts(db_session)
    assert counts["llm_skipped_price_like_posts"] == 6
    assert counts["regex_fallback_rows"] == 4


@pytest.mark.asyncio
async def test_no_alert_without_fallback(
    db_session: AsyncSession,
    mock_telegram,
) -> None:
    await report_parse_fallback(
        db_session,
        ParseStats(inserted=5, llm_empty_with_tokens=0, regex_fallback_rows=0),
    )
    assert mock_telegram.sent == []
    assert await price_sanity_counts(db_session) == {}


@pytest.mark.asyncio
async def test_morning_price_builds_draft_from_fallback(
    db_session: AsyncSession,
    mock_telegram,
    llm_stub,
    seed_suppliers: list,
    seed_channel_supplier,
    seed_markup_rules: list,
) -> None:
    posts = [
        ParserPost(
            post_id=201,
            message_id=201,
            post_date=datetime.now(UTC),
            raw_text="iPhone 15 256GB Black 70000",
            message_link="https://t.me/c/1/201",
        )
    ]

    async def _fake_iter_posts(**kwargs):
        yield posts

    llm_stub.raise_price = LLMProviderError("provider down")
    with patch("app.services.price_service.iter_posts", new=_fake_iter_posts):
        result = await build_morning_price(db_session, mock_telegram)

    assert result["status"] == "ok"
    assert result["items"] >= 1
    draft = await db_session.get(PriceListDraft, result["draft_id"])
    assert draft is not None
    assert draft.review_sources[0]["source"] == "regex"
    texts = [text for _chat_id, text, _markup in mock_telegram.sent]
    assert not any("LLM не отдал цены" in text for text in texts)


@pytest.mark.asyncio
async def test_unapproved_draft_is_reminded_once(
    db_session: AsyncSession,
    mock_telegram,
) -> None:
    draft = PriceListDraft(items=[{"title": "iPhone", "our_price": "1"}], status="pending")
    db_session.add(draft)
    await db_session.flush()

    assert await remind_unapproved_price_draft(db_session, mock_telegram) is True
    texts = [text for _chat_id, text, _markup in mock_telegram.sent]
    assert any(f"неутверждённый прайс #{draft.id}" in text for text in texts)

    mock_telegram.sent.clear()
    assert await remind_unapproved_price_draft(db_session, mock_telegram) is False
    assert mock_telegram.sent == []
