"""Регресс «тихого ok»: пустой утренний прайс обязан назвать причину."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import MarkupRule, ParsedItem, PriceListDraft, RawPrice, Supplier
from app.services.markup_service import invalidate_markup_rules_cache
from app.services.parser_client import ParserClientError
from app.services.price_service import build_morning_price
from tests.conftest import MockTelegramClient

ALERT_MARKER = "[ALERT] Утренний прайс не собран"


@pytest.fixture
def parser_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Детерминированные PARSER_*: иначе результат зависит от боевого .env."""
    monkeypatch.setenv("PARSER_API_URL", "http://parser.test:8000")
    monkeypatch.setenv("PARSER_API_TOKEN", "test-parser-token")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _fail_posts(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    async def _fail(**_kwargs):
        raise ParserClientError(message)
        yield  # pragma: no cover

    monkeypatch.setattr("app.services.price_service.iter_posts", _fail)


def _empty_posts(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none(**_kwargs):
        if False:  # pragma: no cover
            yield []

    monkeypatch.setattr("app.services.price_service.iter_posts", _none)


def _alerts(telegram: MockTelegramClient) -> list[str]:
    return [text for _chat, text, _markup in telegram.sent if ALERT_MARKER in text]


@pytest.mark.asyncio
async def test_parser_401_alerts_auth_reason(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
    parser_env: None,
) -> None:
    _fail_posts(monkeypatch, "parser_http_401")

    result = await build_morning_price(db_session, mock_telegram)

    assert result["status"] == "ok"
    assert "parser_auth" in result["reason"]
    alerts = _alerts(mock_telegram)
    assert alerts
    assert all("парсер отклонил токен" in text for text in alerts)


@pytest.mark.asyncio
async def test_empty_token_is_not_reported_as_auth(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
    parser_env: None,
) -> None:
    monkeypatch.setenv("PARSER_API_TOKEN", "")
    get_settings.cache_clear()
    _fail_posts(monkeypatch, "parser_http_401")

    result = await build_morning_price(db_session, mock_telegram)

    assert result["reason"] == ["parser_token_missing"]
    assert "PARSER_API_TOKEN пуст" in _alerts(mock_telegram)[0]


@pytest.mark.asyncio
async def test_unreachable_parser_alerts(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
    parser_env: None,
) -> None:
    _fail_posts(monkeypatch, "parser_transport_error")

    result = await build_morning_price(db_session, mock_telegram)

    assert result["reason"] == ["parser_unreachable"]
    assert "порт 8000" in _alerts(mock_telegram)[0]


@pytest.mark.asyncio
async def test_no_bound_channels_alerts(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
    parser_env: None,
) -> None:
    result = await build_morning_price(db_session, mock_telegram)

    assert result["reason"] == ["no_bound_channels"]
    assert "не привязан к каналу прайса" in _alerts(mock_telegram)[0]


@pytest.mark.asyncio
async def test_alert_is_deduped_within_window(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
    parser_env: None,
) -> None:
    _fail_posts(monkeypatch, "parser_http_401")

    first = await build_morning_price(db_session, mock_telegram)
    sent_after_first = len(_alerts(mock_telegram))
    second = await build_morning_price(db_session, mock_telegram)

    assert first["reason"] == second["reason"] == ["parser_auth"]
    assert sent_after_first > 0
    assert len(_alerts(mock_telegram)) == sent_after_first


@pytest.mark.asyncio
async def test_draft_present_sends_no_alert(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
    parser_env: None,
) -> None:
    _empty_posts(monkeypatch)
    db_session.add(
        MarkupRule(
            category="iphone_16",
            rule_key="test_iphone_16_alerts",
            model_pattern=r"iphone 16",
            markup_fixed=Decimal("800"),
            priority=50,
            active=True,
        )
    )
    raw = RawPrice(
        supplier_id=seed_channel_supplier.id,
        text="iPhone 16 256 80000",
        content_hash="test-alerts-iphone-16",
        source="channel_post",
        received_at=datetime.now(UTC),
    )
    db_session.add(raw)
    await db_session.flush()
    db_session.add(
        ParsedItem(
            raw_price_id=raw.id,
            sku_key="iphone-16-256",
            model="iPhone 16",
            storage="256",
            price=Decimal("80000.00"),
            currency="RUB",
        )
    )
    await db_session.flush()
    invalidate_markup_rules_cache()

    result = await build_morning_price(db_session, mock_telegram)

    assert result["items"] == 1
    assert result["draft_id"] is not None
    assert "reason" not in result
    assert _alerts(mock_telegram) == []
    drafts = await db_session.scalar(select(func.count()).select_from(PriceListDraft))
    assert drafts == 1


@pytest.mark.asyncio
async def test_partial_drop_alerts_but_draft_still_created(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    seed_markup_rules,
    mock_telegram: MockTelegramClient,
) -> None:
    """Pixel без правила наценки выпадает из черновика — алерт, но черновик есть."""
    from app.services.markup_service import load_rules
    from app.services.price_service import (
        IngestStats,
        _draft_or_alert,
        build_draft_items,
    )

    invalidate_markup_rules_cache()
    rules = await load_rules(db_session)
    aggregated = [
        {
            "sku_key": "iphone 15|256GB|black||",
            "model": "iPhone 15",
            "storage": "256GB",
            "color": "Black",
            "region": None,
            "sim": None,
            "min_price": Decimal("70000"),
            "currency": "RUB",
        },
        {
            "sku_key": "iphone 15|128GB|blue||",
            "model": "iPhone 15",
            "storage": "128GB",
            "color": "Blue",
            "region": None,
            "sim": None,
            "min_price": Decimal("65000"),
            "currency": "RUB",
        },
        {
            "sku_key": "pixel 9|128GB|||",
            "model": "Pixel 9",
            "storage": "128GB",
            "color": None,
            "region": None,
            "sim": None,
            "min_price": Decimal("60000"),
            "currency": "RUB",
        },
    ]
    draft_items = build_draft_items(aggregated, rules, Decimal("500"))
    assert len(draft_items) == 2

    result = await _draft_or_alert(
        db_session,
        mock_telegram,
        result={"status": "ok", "draft_id": None},
        stats=IngestStats(raw_new=0, degraded=0, channels_checked=1, posts_seen=3),
        draft_items=draft_items,
        review_sources=[],
        aggregated_items=len(aggregated),
        unparsed_raw=0,
        low_confidence=0,
    )

    assert result["draft_id"] is not None
    assert result["reason"] == ["partial_price_drop"]
    alerts = [text for _chat, text, _m in mock_telegram.sent if "[ALERT]" in text]
    assert any("потеряно 1 из 3" in text for text in alerts)


@pytest.mark.asyncio
async def test_failed_delivery_does_not_stamp_dedupe(
    db_session: AsyncSession,
    seed_channel_supplier: Supplier,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
    parser_env: None,
) -> None:
    from app.db.models import AppSetting
    from app.telegram.client import TelegramSendError

    _fail_posts(monkeypatch, "parser_http_401")
    original = mock_telegram.send_message
    fail_send = True

    async def _maybe(*args, **kwargs):
        if fail_send:
            raise TelegramSendError("down")
        return await original(*args, **kwargs)

    monkeypatch.setattr(mock_telegram, "send_message", _maybe)

    first = await build_morning_price(db_session, mock_telegram)
    stamps = (
        await db_session.scalars(
            select(AppSetting.key).where(AppSetting.key.like("morning_price_alert:%"))
        )
    ).all()

    assert first["reason"] == ["parser_auth"]
    assert stamps == []

    fail_send = False
    second = await build_morning_price(db_session, mock_telegram)

    assert second["reason"] == ["parser_auth"]
    assert _alerts(mock_telegram)
