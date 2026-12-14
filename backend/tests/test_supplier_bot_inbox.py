"""Inbox ботов поставщиков: миграция, свежесть, клики, флаги."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    AdminAuditLog,
    ParsedItem,
    Quote,
    RawPrice,
    SupplierBotCollectRequest,
    SupplierBotInbox,
    TelegramOutbox,
)
from app.handlers.admin_bot_sources import enable_block_reason
from app.handlers.admin_menu import _PARSER_TAB_LABELS
from app.handlers.business_events import handle_business_message
from app.jobs import run_supplier_bot_sync
from app.services.admin_service import add_supplier
from app.services.price_service import aggregate_today, insert_raw_price
from app.services.supplier_bot_clicks import execute_collect, prepare_click
from app.services.supplier_bot_ingest import ingest_bot_price
from app.telegram.keyboards import CallbackData

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TEST_DB_NAME = "zakupki_migrate_0036"


def _envelope(
    *,
    source_key: str,
    supplier_id: int,
    revision: str,
    text: str,
    message_id: int = 10,
    when: datetime | None = None,
    within: bool = True,
    schema: str = "supplier_bot_feed.v1",
) -> dict:
    moment = when or datetime.now(UTC)
    return {
        "schema": schema,
        "source_key": source_key,
        "backend_supplier_id": supplier_id,
        "business_date": moment.date().isoformat(),
        "business_tz": "Europe/Moscow",
        "source_revision": revision,
        "scenario_version": "feed.v1",
        "scenario_hash": "abc",
        "parts": [
            {
                "index": 0,
                "message_id": message_id,
                "content_type": "text",
                "telegram_message_at": moment.isoformat(),
                "telegram_edited_at": None,
                "text": text,
                "file": None,
            }
        ],
        "file_refs": [],
        "completeness": {
            "parts_seen": 1,
            "min_parts": 1,
            "end_marker_seen": True,
            "complete": True,
        },
        "freshness": {
            "max_age_hours": 8,
            "oldest_part_at": moment.isoformat(),
            "within_business_day": within,
        },
        "collected_at": datetime.now(UTC).isoformat(),
    }


def _base_url() -> str:
    return os.environ.get(
        "TEST_DATABASE_URL",
        os.environ.get(
            "DATABASE_URL",
            "postgresql+asyncpg://zakupki:changeme@127.0.0.1:5432/zakupki",
        ),
    )


def _db_url(name: str) -> str:
    parsed = urlparse(_base_url())
    return urlunparse(parsed._replace(path=f"/{name}"))


def _conn_kwargs(database: str) -> dict[str, object]:
    parsed = urlparse(_base_url().replace("postgresql+asyncpg", "postgresql"))
    return {
        "user": parsed.username,
        "password": parsed.password,
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "database": database,
    }


async def _admin_execute(sql: str) -> None:
    conn = await asyncpg.connect(**_conn_kwargs("postgres"))
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


def _can_create_database() -> bool:
    async def _probe() -> None:
        await _admin_execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"')
        await _admin_execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
        await _admin_execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"')

    try:
        asyncio.run(_probe())
    except (OSError, asyncpg.PostgresError):
        return False
    return True


def _alembic_cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "app" / "migrations"))
    os.environ["DATABASE_URL"] = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    get_settings.cache_clear()
    return cfg


@pytest.mark.skipif(not _can_create_database(), reason="role cannot CREATE DATABASE")
def test_0036_upgrade_downgrade_upgrade() -> None:
    async def _prepare() -> None:
        await _admin_execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE datname = '{TEST_DB_NAME}' AND pid <> pg_backend_pid()"
        )
        await _admin_execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"')
        await _admin_execute(f'CREATE DATABASE "{TEST_DB_NAME}"')

    asyncio.run(_prepare())
    previous = os.environ.get("DATABASE_URL")
    test_url = _db_url(TEST_DB_NAME)
    os.environ["DATABASE_URL"] = test_url
    get_settings.cache_clear()
    cfg = _alembic_cfg(test_url)
    try:
        command.upgrade(cfg, "0035_price_publish_channels")

        async def _seed() -> None:
            conn = await asyncpg.connect(**_conn_kwargs(TEST_DB_NAME))
            try:
                supplier_id = await conn.fetchval(
                    "INSERT INTO suppliers (name) VALUES ('backfill') RETURNING id"
                )
                await conn.execute(
                    """
                    INSERT INTO raw_prices (supplier_id, text, content_hash, source)
                    VALUES ($1, 'old', 'hash-old', 'channel_post')
                    """,
                    supplier_id,
                )
            finally:
                await conn.close()

        asyncio.run(_seed())
        command.upgrade(cfg, "head")

        async def _check_up() -> None:
            conn = await asyncpg.connect(**_conn_kwargs(TEST_DB_NAME))
            try:
                assert await conn.fetchval("SELECT to_regclass('public.supplier_bot_inbox')")
                assert await conn.fetchval("SELECT source_kind FROM raw_prices") == "channel"
                index = await conn.fetchval(
                    """
                    SELECT indexname FROM pg_indexes
                    WHERE indexname = 'uq_supplier_bot_inbox_revision'
                    """
                )
                assert index == "uq_supplier_bot_inbox_revision"
            finally:
                await conn.close()

        asyncio.run(_check_up())
        command.downgrade(cfg, "0035_price_publish_channels")

        async def _check_down() -> None:
            conn = await asyncpg.connect(**_conn_kwargs(TEST_DB_NAME))
            try:
                assert await conn.fetchval("SELECT to_regclass('public.supplier_bot_inbox')") is None
                assert await conn.fetchval("SELECT source FROM raw_prices") == "channel_post"
            finally:
                await conn.close()

        asyncio.run(_check_down())
        command.upgrade(cfg, "head")

        async def _check_again() -> None:
            conn = await asyncpg.connect(**_conn_kwargs(TEST_DB_NAME))
            try:
                assert await conn.fetchval("SELECT to_regclass('public.supplier_bot_inbox')")
            finally:
                await conn.close()

        asyncio.run(_check_again())
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        get_settings.cache_clear()
        asyncio.run(_prepare())
        asyncio.run(_admin_execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"'))


@pytest.mark.asyncio
async def test_ingest_is_idempotent_across_channels(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)

    async def _no_parse(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _no_parse)
    supplier = await add_supplier(db_session, name="Бот")
    supplier.bot_source_key = "shop_bot"
    await db_session.flush()
    for channel in ("feed_snapshot", "business_update", "staff_click"):
        result = await ingest_bot_price(
            db_session,
            source_key="shop_bot",
            ingest_channel=channel,  # type: ignore[arg-type]
            payload=_envelope(
                source_key="shop_bot",
                supplier_id=supplier.id,
                revision=f"rev-{channel}",
                text=f"iPhone {channel} 100000",
                message_id=20,
            ),
        )
        assert result.status == "stored"
        again = await ingest_bot_price(
            db_session,
            source_key="shop_bot",
            ingest_channel=channel,  # type: ignore[arg-type]
            payload=_envelope(
                source_key="shop_bot",
                supplier_id=supplier.id,
                revision=f"rev-{channel}",
                text=f"iPhone {channel} 100000",
                message_id=20,
            ),
        )
        assert again.status == "duplicate"
    count = await db_session.scalar(select(func.count(SupplierBotInbox.id)))
    raw_count = await db_session.scalar(select(func.count(RawPrice.id)))
    assert count == 3
    assert raw_count == 3


@pytest.mark.asyncio
async def test_business_category_text_goes_to_price_parser(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.price_service import ParseStats

    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    seen: list[int] = []

    async def _parsed(_session, raw_ids) -> ParseStats:
        seen.extend(raw_ids)
        return ParseStats(2, 0, 0)

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _parsed)
    supplier = await add_supplier(db_session, name="Категория")
    supplier.bot_source_key = "cat_bot"
    await db_session.flush()
    result = await ingest_bot_price(
        db_session,
        source_key="cat_bot",
        ingest_channel="business_update",
        payload=_envelope(
            source_key="cat_bot",
            supplier_id=supplier.id,
            revision="rev-stale-category",
            text="MacBook Pro 512 150000",
            within=False,
        ),
    )
    assert result.status == "stored"
    assert result.parsed is True
    assert seen


@pytest.mark.asyncio
async def test_edit_supersedes_previous_raw(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)

    async def _no_parse(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _no_parse)
    supplier = await add_supplier(db_session, name="Правка")
    supplier.bot_source_key = "edit_bot"
    await db_session.flush()
    first = await ingest_bot_price(
        db_session,
        source_key="edit_bot",
        ingest_channel="business_update",
        payload=_envelope(
            source_key="edit_bot",
            supplier_id=supplier.id,
            revision="a",
            text="iPhone 15 100000",
            message_id=7,
        ),
    )
    assert first.raw_price_id is not None
    db_session.add(
        ParsedItem(
            raw_price_id=first.raw_price_id,
            sku_key="iphone-15",
            price=Decimal("100000.00"),
            currency="RUB",
        )
    )
    await db_session.flush()
    second = await ingest_bot_price(
        db_session,
        source_key="edit_bot",
        ingest_channel="business_update",
        payload=_envelope(
            source_key="edit_bot",
            supplier_id=supplier.id,
            revision="b",
            text="iPhone 15 90000",
            message_id=7,
        ),
    )
    assert second.status == "stored"
    item = await db_session.scalar(
        select(ParsedItem).where(ParsedItem.raw_price_id == first.raw_price_id)
    )
    assert item is not None
    assert item.condition == "superseded:post_edit"


@pytest.mark.asyncio
async def test_stale_telegram_date_is_not_today_price(
    db_session: AsyncSession,
) -> None:
    supplier = await add_supplier(db_session, name="Свежесть")
    yesterday = datetime.now(UTC) - timedelta(days=2)
    stale, _ = await insert_raw_price(
        db_session,
        supplier_id=supplier.id,
        text="старое 100000",
        source="supplier_bot_feed",
        source_kind="supplier_bot_feed",
        post_date=yesterday,
        telegram_message_at=yesterday,
        freshness_status="stale",
    )
    fresh, _ = await insert_raw_price(
        db_session,
        supplier_id=supplier.id,
        text="канал 110000",
        source="channel_post",
        source_kind="channel",
        post_date=datetime.now(UTC),
    )
    assert stale is not None and fresh is not None
    db_session.add(
        ParsedItem(
            raw_price_id=stale.id,
            sku_key="sku-stale",
            price=Decimal("100000.00"),
            currency="RUB",
        )
    )
    db_session.add(
        ParsedItem(
            raw_price_id=fresh.id,
            sku_key="sku-fresh",
            price=Decimal("110000.00"),
            currency="RUB",
        )
    )
    await db_session.flush()
    rows = await aggregate_today(db_session)
    keys = {row["sku_key"] for row in rows}
    assert "sku-stale" not in keys
    assert "sku-fresh" in keys


@pytest.mark.asyncio
async def test_unknown_schema_does_not_create_price(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    supplier = await add_supplier(db_session, name="Схема")
    supplier.bot_source_key = "schema_bot"
    await db_session.flush()
    result = await ingest_bot_price(
        db_session,
        source_key="schema_bot",
        ingest_channel="feed_snapshot",
        payload=_envelope(
            source_key="schema_bot",
            supplier_id=supplier.id,
            revision="bad",
            text="100",
            schema="supplier_bot_feed.v0",
        ),
    )
    assert result.error_code == "schema_unsupported"
    assert await db_session.scalar(select(func.count(RawPrice.id))) == 0


@pytest.mark.asyncio
async def test_clicks_denied_and_repeat_does_not_post(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "supplier_bot_clicks_enabled", False)
    denied = await prepare_click(
        db_session,
        source_key="shop_bot",
        message_id=1,
        callback_data="cat:1",
        button_text="iPhone",
        kind="callback",
        allowlist=["cat:1"],
        enabled=True,
        consent_ref="consent-1",
        operator_telegram_id=1,
    )
    assert denied.detail == "нет транспорта"

    monkeypatch.setattr(get_settings(), "supplier_bot_clicks_enabled", True)
    word = await prepare_click(
        db_session,
        source_key="shop_bot",
        message_id=1,
        callback_data="order",
        button_text="Оформить заказ",
        kind="callback",
        allowlist=["order"],
        enabled=True,
        consent_ref="consent-1",
        operator_telegram_id=1,
    )
    assert word.detail == "bot_click_denied"
    missing = await prepare_click(
        db_session,
        source_key="shop_bot",
        message_id=2,
        callback_data="cat:2",
        button_text="iPhone 15",
        kind="callback",
        allowlist=[],
        enabled=True,
        consent_ref="consent-1",
        operator_telegram_id=1,
    )
    assert missing.detail == "bot_click_denied"
    no_consent = await prepare_click(
        db_session,
        source_key="shop_bot",
        message_id=3,
        callback_data="order",
        button_text="Оформить заказ",
        kind="callback",
        allowlist=["order"],
        enabled=True,
        consent_ref=None,
        operator_telegram_id=1,
    )
    assert no_consent.detail == "bot_click_denied"

    posts: list[dict] = []

    async def _post(body: dict) -> dict:
        posts.append(body)
        return {"collect_request_id": body["collect_request_id"]}

    async def _get(collect_id: str) -> dict:
        return {"state": "pending", "error_code": "bot_collect_timeout"}

    monkeypatch.setattr("app.services.parser_client.post_bot_click", _post)
    monkeypatch.setattr("app.services.parser_client.get_bot_collect", _get)
    first = await prepare_click(
        db_session,
        source_key="shop_bot",
        message_id=4,
        callback_data="cat:4",
        button_text="iPhone 15 128",
        kind="callback",
        allowlist=["cat:4"],
        enabled=True,
        consent_ref="consent-1",
        operator_telegram_id=42,
    )
    assert first.created is True and first.collect_id is not None
    outcome = await execute_collect(db_session, first.collect_id, quiet_seconds=30)
    assert outcome["status"] == "unknown"
    assert outcome["detail"] == "клик не повторяем"
    second = await prepare_click(
        db_session,
        source_key="shop_bot",
        message_id=4,
        callback_data="cat:4",
        button_text="iPhone 15 128",
        kind="callback",
        allowlist=["cat:4"],
        enabled=True,
        consent_ref="consent-1",
        operator_telegram_id=42,
    )
    assert second.created is False
    await execute_collect(db_session, first.collect_id, quiet_seconds=30)
    assert len(posts) == 1
    audit = await db_session.scalar(
        select(func.count(AdminAuditLog.id)).where(AdminAuditLog.action == "supplier_bot_click")
    )
    assert audit == 1
    row = await db_session.get(SupplierBotCollectRequest, first.collect_id)
    assert row is not None
    assert row.status == "unknown"


def test_auto_publish_flag_blocks_bot_prices() -> None:
    from app.services.channel_sku_price_service import supplier_bot_may_publish

    assert supplier_bot_may_publish("supplier_bot_feed") is False
    assert supplier_bot_may_publish("supplier_bot_click") is False
    assert supplier_bot_may_publish(None) is True


def test_collected_price_line_shows_purchase_and_markup() -> None:
    from app.services.price_service import format_collected_price_lines

    text = format_collected_price_lines(
        [
            {
                "title": "iPhone 18 Pro 256 бургунди",
                "purchase": "180000",
                "our_price": "190000",
            }
        ],
        None,
    )
    assert text == "iPhone 18 Pro 256 бургунди — 180 000 ₽ — 190 000 ₽"


def test_enable_needs_supplier_and_feed_passport() -> None:
    from app.handlers.admin_bot_sources import peer_wait_reason

    assert enable_block_reason({}) == "нет поставщика"
    assert enable_block_reason({"supplier_id": 1}) == "не выбран паспорт ленты"
    assert enable_block_reason({"supplier_id": 1, "feed": True}) is None
    from app.handlers.admin_bot_sources import source_is_listed

    assert source_is_listed({"source_key": "a", "archived_at": None}) is True
    assert source_is_listed({"source_key": "a", "archived_at": "2026-01-01"}) is False
    assert len(_PARSER_TAB_LABELS) == 3
    assert peer_wait_reason({"peer_resolve_state": "resolved", "peer_kind": "bot"}) is None
    pending = peer_wait_reason({"peer_resolve_state": "pending"})
    assert pending is not None
    assert "SUPPLIER_BOT_FEED_ENABLED" in pending
    failed = peer_wait_reason({"peer_resolve_state": "failed", "peer_resolve_error": "peer_not_bot"})
    assert failed is not None
    assert "peer_not_bot" in failed


@pytest.mark.asyncio
async def test_ingest_flag_off_skips_job(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = False

    async def _sources() -> list:
        nonlocal called
        called = True
        return []

    monkeypatch.setattr("app.services.parser_client.list_bot_sources", _sources)
    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", False)
    result = await run_supplier_bot_sync(db_session, telegram=None)  # type: ignore[arg-type]
    assert result["status"] == "skipped"
    assert called is False


@pytest.mark.asyncio
async def test_business_bot_message_does_not_create_quote(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.models import BusinessConnection

    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_bot_business_channel_enabled", True)

    async def _no_parse(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _no_parse)
    supplier = await add_supplier(db_session, name="Их бот", telegram_id=555001)
    supplier.bot_source_key = "their_bot"
    supplier.bot_peer_id = 777
    supplier.bot_enabled = True
    supplier.bot_business_connection_id = "bc-test-connection"
    db_session.add(
        BusinessConnection(
            tg_user_id=910009,
            business_connection_id="bc-test-connection",
            can_reply=True,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    await db_session.flush()
    status = await handle_business_message(
        db_session,
        {
            "business_connection_id": "bc-test-connection",
            "sender_business_bot": {"id": 777},
            "chat": {"id": 777, "type": "private"},
            "message_id": 15,
            "date": int(datetime.now(UTC).timestamp()),
            "text": "iPhone 15 100000",
            "from": {"id": 777, "is_bot": True},
        },
        telegram=None,  # type: ignore[arg-type]
    )
    assert status == "ignored"
    assert await db_session.scalar(select(func.count(Quote.id))) == 0
    inbox = await db_session.scalar(select(func.count(SupplierBotInbox.id)))
    assert inbox == 1

    other = await handle_business_message(
        db_session,
        {
            "business_connection_id": "bc-test-connection",
            "sender_business_bot": {"id": 888},
            "chat": {"id": 888, "type": "private"},
            "message_id": 16,
            "date": int(datetime.now(UTC).timestamp()),
            "text": "не наш бот",
            "from": {"id": 888, "is_bot": True},
        },
        telegram=None,  # type: ignore[arg-type]
    )
    assert other == "ignored"
    assert await db_session.scalar(select(func.count(SupplierBotInbox.id))) == 1


@pytest.mark.asyncio
async def test_business_message_collects_new_bot_text_into_draft(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.models import BusinessConnection
    from tests.conftest import MockTelegramClient

    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_bot_business_channel_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_rfq_enabled", False)
    drafts: list[int] = []

    async def _parsed(*_args, **_kwargs) -> int:
        return 1

    async def _draft(*_args, **_kwargs) -> dict:
        drafts.append(1)
        return {"draft_id": 4}

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _parsed)
    monkeypatch.setattr("app.services.price_service.rebuild_today_draft", _draft)
    supplier = await add_supplier(db_session, name="Лента", telegram_id=555002)
    supplier.bot_source_key = "live_bot"
    supplier.bot_peer_id = 777
    supplier.bot_enabled = True
    db_session.add(
        BusinessConnection(
            tg_user_id=910010,
            business_connection_id="bc-live",
            can_reply=True,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    status = await handle_business_message(
        db_session,
        {
            "business_connection_id": "bc-live",
            "chat": {"id": 777, "type": "private"},
            "message_id": 21,
            "date": int(datetime.now(UTC).timestamp()),
            "text": "iPhone 15 128 80000",
            "from": {"id": 777, "is_bot": True},
        },
        telegram=telegram,
    )
    assert status == "ignored"
    assert supplier.bot_business_connection_id == "bc-live"
    assert drafts == [1]
    # Уведомление идёт через outbox: прямых отправок в этом пути больше нет.
    assert telegram.sent == []
    notices = await _feed_notices(db_session)
    chat_ids = [row.chat_id for row in notices]
    # Владелец бизнес-подключения идёт первым, операторы — чтобы уведомление не
    # пропало, если актор не читает лички.
    assert chat_ids[0] == 910010
    assert set(chat_ids) >= await _operator_chats(db_session)
    assert len(chat_ids) == len(set(chat_ids))
    assert notices[0].kind == "supplier_bot_feed"
    assert notices[0].dedupe_key.startswith("supplier_bot_feed:live_bot:")
    assert "iPhone 15 128 80000" in notices[0].text
    own = await handle_business_message(
        db_session,
        {
            "business_connection_id": "bc-live",
            "chat": {"id": 777, "type": "private"},
            "message_id": 22,
            "date": int(datetime.now(UTC).timestamp()),
            "text": "это написал владелец",
            "from": {"id": 910010},
        },
        telegram=telegram,
    )
    assert own == "ignored"
    assert drafts == [1]
    assert await db_session.scalar(select(func.count(SupplierBotInbox.id))) == 1


@pytest.mark.asyncio
async def test_business_price_update_notifies_same_chats(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После разбора в те же чаты уходит «прайс утверждён»."""
    from app.db.models import BusinessConnection
    from tests.conftest import MockTelegramClient

    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_bot_business_channel_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_rfq_enabled", False)

    async def _parsed(*_args, **_kwargs) -> int:
        return 1

    async def _draft(*_args, **_kwargs) -> dict:
        return {"draft_id": 9, "approve_outcome": "approved"}

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _parsed)
    monkeypatch.setattr("app.services.price_service.rebuild_today_draft", _draft)
    supplier = await add_supplier(db_session, name="Лента", telegram_id=555003)
    supplier.bot_source_key = "live_bot"
    supplier.bot_peer_id = 777
    supplier.bot_enabled = True
    db_session.add(
        BusinessConnection(
            tg_user_id=910010,
            business_connection_id="bc-live",
            can_reply=True,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    await db_session.flush()
    await handle_business_message(
        db_session,
        {
            "business_connection_id": "bc-live",
            "chat": {"id": 777, "type": "private"},
            "message_id": 51,
            "date": int(datetime.now(UTC).timestamp()),
            "text": "iPhone 15 128 80000",
            "from": {"id": 777, "is_bot": True},
        },
        telegram=MockTelegramClient(),
    )
    rows = list(
        (
            await db_session.execute(
                select(TelegramOutbox)
                .where(TelegramOutbox.kind == "supplier_bot_price_updated")
                .order_by(TelegramOutbox.id)
            )
        ).scalars()
    )
    feed = await _feed_notices(db_session)
    assert rows
    assert [row.chat_id for row in rows] == [row.chat_id for row in feed]
    assert all(row.text == "Прайс #9 утверждён и опубликован" for row in rows)


@pytest.mark.asyncio
async def test_start_sends_command_and_deleted_price_leaves_the_draft(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal

    from app.db.models import BusinessConnection, ParsedItem, RawPrice
    from app.services.supplier_bot_business import maybe_note_business_delete
    from tests.conftest import MockTelegramClient

    monkeypatch.setattr(get_settings(), "supplier_bot_business_channel_enabled", True)
    supplier = await add_supplier(db_session, name="Категории", telegram_id=555003)
    supplier.bot_source_key = "menu_bot"
    supplier.bot_peer_id = 4242
    supplier.bot_enabled = True
    supplier.bot_business_connection_id = "bc-menu"
    db_session.add(
        BusinessConnection(
            tg_user_id=910011,
            business_connection_id="bc-menu",
            can_reply=True,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    raw = RawPrice(
        supplier_id=supplier.id,
        text="iPhone 15 80000",
        content_hash="menu-bot-price-1",
        source="supplier_bot_business",
        source_kind="supplier_bot_business",
        source_post_id=50,
    )
    db_session.add(raw)
    await db_session.flush()
    db_session.add(
        ParsedItem(
            raw_price_id=raw.id,
            sku_key="iphone-15",
            price=Decimal("80000.00"),
            currency="RUB",
        )
    )
    await db_session.flush()
    telegram = MockTelegramClient()
    await maybe_note_business_delete(
        db_session,
        {
            "business_connection_id": "bc-menu",
            "chat": {"id": 4242},
            "message_ids": [50],
        },
        telegram=telegram,
    )
    item = await db_session.scalar(select(ParsedItem).where(ParsedItem.raw_price_id == raw.id))
    assert item is not None
    assert item.condition is None


@pytest.mark.asyncio
async def test_window_expired_is_diagnostic(
    db_session: AsyncSession,
) -> None:
    from app.services.supplier_bot_business import business_status_codes

    supplier = await add_supplier(db_session, name="Окно")
    supplier.bot_source_key = "window_bot"
    supplier.bot_business_connection_id = "bc-window-0001"
    from app.db.models import BusinessConnection

    db_session.add(
        BusinessConnection(
            tg_user_id=42,
            business_connection_id="bc-window-0001",
            can_reply=False,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    await db_session.flush()
    codes = await business_status_codes(db_session, supplier)
    assert "business_rights_missing" in codes
    assert "bc-window-0001" not in " ".join(codes)


@pytest.mark.asyncio
async def test_parser_run_tab_two_does_not_start_morning_price(
    webhook_client: AsyncClient,
    webhook_headers: dict[str, str],
    seed_owner,
    mock_telegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import jobs
    from tests.test_admin_menu import OWNER_TG_ID, _callback_payload

    calls: list[str] = []

    async def _morning(*_args, **_kwargs) -> dict:
        calls.append("morning")
        return {"status": "ok"}

    async def _feeds(*_args, **_kwargs) -> None:
        calls.append("feeds")

    monkeypatch.setattr(jobs, "run_morning_price", _morning)
    monkeypatch.setattr("app.handlers.admin_bot_sources.run_bot_feeds", _feeds)
    response = await webhook_client.post(
        "/telegram/webhook",
        json=_callback_payload(
            OWNER_TG_ID,
            "cb_bot_tab",
            CallbackData(namespace="admin", action="parser_run", arg=2),
        ),
        headers=webhook_headers,
    )
    assert response.json()["status"] == "ok"
    assert calls == ["feeds"]


@pytest.mark.asyncio
async def test_supplier_bot_card_deletes_the_feed(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.handlers.admin_bot_sources import bot_tab_rows, handle_bot_action
    from tests.conftest import MockTelegramClient

    supplier = await add_supplier(db_session, name="Прайс", telegram_id=910111)
    supplier.bot_source_key = "pricebot"
    supplier.bot_enabled = True
    await db_session.flush()

    async def _list() -> list[dict]:
        return [
            {
                "source_key": "pricebot",
                "bot_username": "pricebot",
                "enabled": True,
                "archived_at": None,
                "feed": {"max_age_hours": 8},
                "backend_supplier_id": supplier.id,
            }
        ]

    patched: dict = {}

    async def _patch(key: str, body: dict) -> dict:
        patched.clear()
        patched.update(body)
        return {
            "source_key": key,
            "bot_username": "pricebot",
            "enabled": bool(body.get("enabled", True)),
            "archived_at": "now" if body.get("archive") else None,
            "feed": body.get("feed") or {"max_age_hours": 8},
            "backend_supplier_id": body.get("backend_supplier_id", supplier.id),
            "bot_peer_id": 5,
        }

    async def _get(key: str) -> dict:
        return {
            "source_key": key,
            "bot_username": "pricebot",
            "enabled": True,
            "archived_at": None,
            "feed": {"max_age_hours": 8},
            "backend_supplier_id": supplier.id,
        }

    async def _ready() -> tuple[bool, dict]:
        return True, {"status": "ok"}

    monkeypatch.setattr("app.handlers.admin_bot_sources.parser_client.list_bot_sources", _list)
    monkeypatch.setattr("app.handlers.admin_bot_sources.parser_client.patch_bot_source", _patch)
    monkeypatch.setattr("app.handlers.admin_bot_sources.parser_client.get_bot_source", _get)
    monkeypatch.setattr("app.handlers.admin_bot_sources.parser_client.fetch_parser_ready", _ready)

    telegram = MockTelegramClient()
    rows = await bot_tab_rows(db_session)
    flat = [button for row in rows for button in row]
    assert any(button["text"] == "@pricebot" for button in flat)
    labels = {button["text"] for button in flat}
    assert "⏸ Пауза всех лент" not in labels
    assert "Разрешить клики" not in labels
    delete = next(button for button in flat if button["text"] == "Удалить")
    ref_id = int(delete["callback_data"].split(":")[2])

    opened = await handle_bot_action(db_session, telegram, 1, 42, "bot_open", ref_id, 0, 10)
    assert opened is True
    labels = [button["text"] for row in telegram.edited[-1][3]["inline_keyboard"] for button in row]
    assert "Сменить поставщика" in labels

    other = await add_supplier(db_session, name="Другой", telegram_id=910112)
    await db_session.flush()
    rebound = await handle_bot_action(
        db_session, telegram, 1, 42, "bot_bind_pick", ref_id, other.id, 10
    )
    assert rebound is True
    assert patched["backend_supplier_id"] == other.id
    assert supplier.bot_source_key is None
    assert other.bot_source_key == "pricebot"
    assert "другому поставщику" not in (telegram.sent[-1][1] if telegram.sent else "")

    deleted = await handle_bot_action(db_session, telegram, 1, 42, "bot_del_yes", ref_id, 0, 10)
    assert deleted is True
    assert patched["archive"] is True
    assert patched["enabled"] is False
    assert supplier.bot_source_key is None
    assert supplier.bot_enabled is False


async def _feed_notices(session: AsyncSession) -> list[TelegramOutbox]:
    rows = await session.execute(
        select(TelegramOutbox)
        .where(TelegramOutbox.kind == "supplier_bot_feed")
        .order_by(TelegramOutbox.id)
    )
    return list(rows.scalars().all())


async def _operator_chats(session: AsyncSession) -> set[int]:
    from app.services.alert_service import list_operator_destinations

    return {int(chat_id) for chat_id in await list_operator_destinations(session)}


def _business_payload(message_id: int, text: str) -> dict:
    return {
        "business_connection_id": "bc-live",
        "chat": {"id": 777, "type": "private"},
        "message_id": message_id,
        "date": 1_750_000_000 + message_id,
        "text": text,
        "from": {"id": 777, "is_bot": True},
    }


async def _live_feed_setup(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, *, with_request: bool = False
):
    """Бот-поставщик с живым бизнес-подключением; разбор и черновик — заглушки."""
    from app.db.models import (
        BusinessConnection,
        Employee,
        Owner,
        Quote,
        QuoteSource,
        Request,
        RequestStatus,
    )
    from tests.conftest import MockTelegramClient

    monkeypatch.setattr(get_settings(), "supplier_bot_ingest_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_bot_business_channel_enabled", True)
    monkeypatch.setattr(get_settings(), "supplier_rfq_enabled", False)

    async def _parsed(*_args, **_kwargs) -> int:
        return 1

    async def _draft(*_args, **_kwargs) -> dict:
        return {"draft_id": 4}

    monkeypatch.setattr("app.services.supplier_bot_ingest.parse_raw_prices_for_ids", _parsed)
    monkeypatch.setattr("app.services.price_service.rebuild_today_draft", _draft)
    supplier = await add_supplier(db_session, name="Лента", telegram_id=555002)
    supplier.bot_source_key = "live_bot"
    supplier.bot_peer_id = 777
    supplier.bot_enabled = True
    db_session.add(
        BusinessConnection(
            tg_user_id=910010,
            business_connection_id="bc-live",
            can_reply=True,
            can_read_messages=True,
            is_enabled=True,
        )
    )
    if with_request:
        employee = Employee(telegram_id=100100100, name="Сотрудник ленты", active=True)
        db_session.add(employee)
        await db_session.flush()
        request = Request(
            group_chat_id=-1001234567890,
            employee_id=employee.id,
            source_text="iPhone 15 128",
            status=RequestStatus.open,
        )
        db_session.add(request)
        await db_session.flush()
        db_session.add_all([
            Quote(
                request_id=request.id,
                supplier_id=supplier.id,
                price_initial=Decimal("80000.00"),
                source=QuoteSource.manual,
                available=True,
            ),
            Owner(telegram_id=300300300, name="Владелец ленты", dm_ok=True),
        ])
    await db_session.flush()
    return supplier, MockTelegramClient()


@pytest.mark.asyncio
async def test_duplicate_revision_queues_one_notice(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повтор вебхука того же сообщения не спамит: одна строка на пару «ревизия + чат»."""
    _, telegram = await _live_feed_setup(db_session, monkeypatch)
    payload = _business_payload(31, "iPhone 15 128 80000")
    await handle_business_message(db_session, payload, telegram=telegram)
    first = await _feed_notices(db_session)
    assert len(first) == len({row.dedupe_key for row in first})
    await handle_business_message(db_session, payload, telegram=telegram)
    keys = [row.dedupe_key for row in first]
    assert [row.dedupe_key for row in await _feed_notices(db_session)] == keys
    await handle_business_message(db_session, _business_payload(32, "MacBook Air 13 120000"), telegram=telegram)
    notices = await _feed_notices(db_session)
    assert len(notices) == 2 * len(first)
    assert len({row.dedupe_key.rsplit(":", 2)[1] for row in notices}) == 2


@pytest.mark.asyncio
async def test_notice_reaches_business_actor_request_staff_and_owner(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Владелец бизнес-канала, сотрудник открытой заявки и владельцы dm_ok."""
    _, telegram = await _live_feed_setup(db_session, monkeypatch, with_request=True)
    await handle_business_message(db_session, _business_payload(41, "iPhone 15 128 80000"), telegram=telegram)
    notices = await _feed_notices(db_session)
    chat_ids = [row.chat_id for row in notices]
    assert chat_ids[0] == 910010
    assert {100100100} <= set(chat_ids)
    assert set(chat_ids) >= await _operator_chats(db_session)
    assert len(chat_ids) == len(set(chat_ids))
    assert all("iPhone 15 128 80000" in row.text for row in notices)
    assert all(row.status == "pending" for row in notices)
