"""PostgreSQL contracts for the passive supplier-bot feed."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.db.models import (
    ParserChannel,
    ParserPost,
    SupplierBotOutbox,
    SupplierBotRun,
    SupplierBotRunState,
    SupplierBotSource,
)
from app.supplier_bot.feed_service import create_feed_source
from app.supplier_bot.service import acknowledge_snapshot, claim_next_run
from tests.pg_cleanup import truncate_parser_tables

PARSER_TEST_DATABASE_URL = os.environ.get("PARSER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not PARSER_TEST_DATABASE_URL,
    reason="PARSER_TEST_DATABASE_URL not set",
)
PARSER_ROOT = Path(__file__).resolve().parents[1]


def _cfg() -> Config:
    cfg = Config(str(PARSER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PARSER_ROOT / "app" / "migrations"))
    return cfg


@pytest.fixture(scope="module")
def migrated_url() -> str:
    assert PARSER_TEST_DATABASE_URL is not None
    os.environ["DATABASE_URL"] = PARSER_TEST_DATABASE_URL
    get_settings.cache_clear()
    command.upgrade(_cfg(), "head")
    command.downgrade(_cfg(), "0009_supplier_bot_pilot")
    command.upgrade(_cfg(), "head")
    return PARSER_TEST_DATABASE_URL


@pytest_asyncio.fixture
async def pg_factory(
    migrated_url: str,
) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await truncate_parser_tables(session)
    yield factory
    await engine.dispose()


def _feed() -> dict[str, object]:
    return {
        "business_tz": "Europe/Moscow",
        "expected_daily_time": "10:00",
        "window_minutes": 60,
        "min_parts": 1,
        "max_parts": 3,
        "max_age_hours": 20,
        "allowed_content_types": ["text"],
    }


async def _counts(session: AsyncSession) -> tuple[int, int]:
    channels = await session.scalar(select(func.count()).select_from(ParserChannel))
    posts = await session.scalar(select(func.count()).select_from(ParserPost))
    return int(channels or 0), int(posts or 0)


@pytest.mark.asyncio
async def test_feed_source_does_not_touch_parser_tables(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        before = await _counts(session)
        await create_feed_source(
            session,
            source_key="feed_one",
            bot_username="price_bot",
            bot_peer_id=None,
            backend_supplier_id=41,
            scenario_version="v3",
            feed_raw=_feed(),
            consent_ref="consent",
            approved_by="owner",
            approved_at=datetime.now(UTC),
            enabled=False,
            settings=get_settings(),
        )
        await session.commit()
        assert await _counts(session) == before


@pytest.mark.asyncio
async def test_one_active_feed_run_and_one_revision(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        source = await create_feed_source(
            session,
            source_key="feed_two",
            bot_username="price_bot",
            bot_peer_id=4242,
            backend_supplier_id=42,
            scenario_version="v3",
            feed_raw=_feed(),
            consent_ref="consent",
            approved_by="owner",
            approved_at=datetime.now(UTC),
            enabled=False,
            settings=get_settings(),
        )
        await session.commit()
        source_id = source.id
        day = date(2026, 12, 1)
        now = datetime.now(UTC)
        first = SupplierBotRun(
            id=uuid4(),
            source_id=source_id,
            scenario_hash=source.scenario_hash,
            deadline=now + timedelta(hours=2),
            business_date=day,
            state=SupplierBotRunState.pending,
        )
        session.add(first)
        await session.commit()
        second = SupplierBotRun(
            id=uuid4(),
            source_id=source_id,
            scenario_hash=source.scenario_hash,
            deadline=now + timedelta(hours=2),
            business_date=day,
            state=SupplierBotRunState.running,
        )
        session.add(second)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    async with pg_factory() as session:
        source = await session.scalar(
            select(SupplierBotSource).where(SupplierBotSource.source_key == "feed_two")
        )
        assert source is not None
        run = await session.scalar(select(SupplierBotRun))
        assert run is not None
        row = SupplierBotOutbox(
            source_id=source.id,
            run_id=run.id,
            source_revision="a" * 64,
            snapshot_json={"schema": "supplier_bot_feed.v1"},
            file_refs=[],
        )
        session.add(row)
        await session.commit()
        run.state = SupplierBotRunState.completed
        await session.commit()
        duplicate = SupplierBotOutbox(
            source_id=source.id,
            run_id=run.id,
            source_revision="a" * 64,
            snapshot_json={"schema": "supplier_bot_feed.v1"},
            file_refs=[],
        )
        session.add(duplicate)
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()

    async with pg_factory() as session:
        source = await session.scalar(
            select(SupplierBotSource).where(SupplierBotSource.source_key == "feed_two")
        )
        assert source is not None
        acknowledged_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        assert await acknowledge_snapshot(
            session,
            source_key="feed_two",
            source_revision="a" * 64,
            now=acknowledged_at,
        )
        await session.commit()
        again = await acknowledge_snapshot(
            session,
            source_key="feed_two",
            source_revision="a" * 64,
            now=acknowledged_at + timedelta(hours=1),
        )
        await session.commit()
        assert again is True
        stored = await session.scalar(select(SupplierBotOutbox))
        assert stored is not None
        assert stored.acknowledged_at == acknowledged_at


@pytest.mark.asyncio
async def test_pilot_claim_skips_broadcast_feed(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        source = await create_feed_source(
            session,
            source_key="feed_three",
            bot_username="price_bot",
            bot_peer_id=4343,
            backend_supplier_id=43,
            scenario_version="v3",
            feed_raw=_feed(),
            consent_ref="consent",
            approved_by="owner",
            approved_at=datetime.now(UTC),
            enabled=False,
            settings=get_settings(),
        )
        source.enabled = True
        source.peer_resolve_state = "resolved"
        now = datetime.now(UTC)
        session.add(
            SupplierBotRun(
                id=uuid4(),
                source_id=source.id,
                scenario_hash=source.scenario_hash,
                deadline=now + timedelta(hours=1),
                business_date=date(2026, 12, 1),
                state=SupplierBotRunState.pending,
            )
        )
        await session.commit()
        claimed = await claim_next_run(
            session,
            now=now,
            lease_seconds=60,
            pilot_enabled=True,
        )
        assert claimed is None
        await session.commit()
