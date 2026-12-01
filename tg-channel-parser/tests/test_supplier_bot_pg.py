"""PostgreSQL durability contracts for supplier-bot pilot."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models import (
    SupplierBotAction,
    SupplierBotActionState,
    SupplierBotActionType,
    SupplierBotOutbox,
    SupplierBotRun,
    SupplierBotRunState,
    SupplierBotSource,
)
from app.supplier_bot.scenario import parse_scenario, scenario_hash
from app.supplier_bot.service import (
    ActionAlreadyAttemptedError,
    ActiveRunExistsError,
    LeaseLostError,
    RunNotActiveError,
    RunNotFoundError,
    acknowledge_snapshot,
    cancel_run,
    claim_next_run,
    create_run,
    expire_stale_runs,
    list_snapshots,
    mark_action_unknown,
    prepare_action_intent,
)
from tests.pg_cleanup import truncate_parser_tables

PARSER_TEST_DATABASE_URL = os.environ.get("PARSER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not PARSER_TEST_DATABASE_URL,
    reason="PARSER_TEST_DATABASE_URL not set",
)
PARSER_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def migrated_url() -> str:
    assert PARSER_TEST_DATABASE_URL is not None
    os.environ["DATABASE_URL"] = PARSER_TEST_DATABASE_URL
    from app.config import get_settings

    get_settings.cache_clear()
    cfg = Config(str(PARSER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PARSER_ROOT / "app" / "migrations"))
    command.upgrade(cfg, "head")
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


async def _seed_source(session: AsyncSession) -> SupplierBotSource:
    scenario = parse_scenario(
        {
            "version": "v1",
            "actions": [{"type": "send_text", "key": "request", "text": "/price"}],
        }
    )
    source = SupplierBotSource(
        source_key="supplier_one",
        backend_supplier_id=1,
        bot_username="supplier_price_bot",
        bot_peer_id=123456,
        scenario_version="v1",
        scenario_hash=scenario_hash(scenario),
        scenario_json=scenario.model_dump(mode="json"),
        consent_ref="test-consent",
        approved_by="test-owner",
        approved_at=datetime.now(UTC),
        enabled=True,
    )
    session.add(source)
    await session.commit()
    return source


async def _create(factory: async_sessionmaker[AsyncSession], *, dry_run: bool = True):
    async with factory() as session:
        run = await create_run(
            session,
            source_key="supplier_one",
            dry_run=dry_run,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
        await session.commit()
        return run


@pytest.mark.asyncio
async def test_only_one_active_run_per_source(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    run = await _create(pg_factory)
    assert run.state == SupplierBotRunState.pending
    with pytest.raises(ActiveRunExistsError):
        await _create(pg_factory)


@pytest.mark.asyncio
async def test_claim_is_exclusive_and_fencing_increments(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    run = await _create(pg_factory)

    async def claim() -> SupplierBotRun | None:
        async with pg_factory() as session:
            claimed = await claim_next_run(
                session,
                now=datetime.now(UTC),
                lease_seconds=60,
                pilot_enabled=True,
            )
            await session.commit()
            return claimed

    first, second = await asyncio.gather(claim(), claim())
    assert {row.id for row in (first, second) if row} == {run.id}
    assert next(row for row in (first, second) if row).fence == 1

    async with pg_factory() as session:
        await session.execute(
            update(SupplierBotRun)
            .where(SupplierBotRun.id == run.id)
            .values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    async with pg_factory() as session:
        reclaimed = await claim_next_run(
            session,
            now=datetime.now(UTC),
            lease_seconds=60,
            pilot_enabled=True,
        )
        assert reclaimed is not None
        assert reclaimed.fence == 2
        await session.commit()


@pytest.mark.asyncio
async def test_unknown_action_requires_operator_and_is_not_repeated(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    await _create(pg_factory)
    now = datetime.now(UTC)
    async with pg_factory() as session:
        run = await claim_next_run(
            session, now=now, lease_seconds=60, pilot_enabled=True
        )
        assert run is not None
        action = await prepare_action_intent(
            session,
            run=run,
            expected_fence=run.fence,
            step_key="request",
            action_type=SupplierBotActionType.send_text,
            payload={"text": "/price"},
            random_id=42,
        )
        assert action.state == SupplierBotActionState.intent
        assert action.random_id == 42
        with pytest.raises(ActionAlreadyAttemptedError):
            await prepare_action_intent(
                session,
                run=run,
                expected_fence=run.fence,
                step_key="request",
                action_type=SupplierBotActionType.send_text,
                payload={"text": "/price"},
            )
        await mark_action_unknown(
            session, action=action, run=run, expected_fence=run.fence
        )
        assert action.attempts == 1
        await session.commit()
        run_id = run.id

    async with pg_factory() as session:
        run = await session.get(SupplierBotRun, run_id)
        assert run is not None
        assert run.state == SupplierBotRunState.requires_operator
        assert run.error_code == "action_result_unknown"
        assert run.lease_until is None


@pytest.mark.asyncio
async def test_expired_intent_becomes_unknown(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    now = datetime.now(UTC)
    async with pg_factory() as session:
        run = await create_run(
            session,
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=1,
            max_actions=12,
            pilot_enabled=True,
            now=now - timedelta(seconds=10),
        )
        run.state = SupplierBotRunState.running
        run.lease_until = now - timedelta(seconds=1)
        session.add(
            SupplierBotAction(
                run_id=run.id,
                step_key="request",
                action_type=SupplierBotActionType.send_text,
                payload_json={"text": "/price"},
                random_id=42,
            )
        )
        await session.commit()
        run_id = run.id

    async with pg_factory() as session:
        assert await expire_stale_runs(session, now=now) == 1
        await session.commit()
    async with pg_factory() as session:
        run = await session.get(SupplierBotRun, run_id)
        assert run is not None
        assert run.state == SupplierBotRunState.requires_operator


@pytest.mark.asyncio
async def test_snapshot_delivery_is_idempotent_and_acknowledged(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        source = await _seed_source(session)
        run = await create_run(
            session,
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
        run.state = SupplierBotRunState.completed
        snapshot = SupplierBotOutbox(
            source_id=source.id,
            run_id=run.id,
            source_revision="revision-1",
            snapshot_json={"raw_text": "iPhone 15 70000"},
        )
        session.add(snapshot)
        await session.commit()

    now = datetime.now(UTC)
    async with pg_factory() as session:
        first = await list_snapshots(
            session, source_key="supplier_one", after_id=0, limit=10
        )
        assert len(first) == 1
        assert first[0].delivery_state.value == "pending"
        await session.commit()
    async with pg_factory() as session:
        assert await acknowledge_snapshot(
            session, source_key="supplier_one", source_revision="revision-1", now=now
        )
        await session.commit()
    later = now + timedelta(days=1)
    async with pg_factory() as session:
        assert await acknowledge_snapshot(
            session,
            source_key="supplier_one",
            source_revision="revision-1",
            now=later,
        )
        await session.commit()
        rows = list((await session.execute(select(SupplierBotOutbox))).scalars())
        assert len(rows) == 1
        assert rows[0].acknowledged_at == now


async def _attempt_create(factory: async_sessionmaker[AsyncSession]) -> SupplierBotRun | None:
    async with factory() as session:
        try:
            run = await create_run(
                session,
                source_key="supplier_one",
                dry_run=True,
                timeout_seconds=300,
                max_actions=12,
                pilot_enabled=True,
            )
        except ActiveRunExistsError:
            await session.rollback()
            return None
        await session.commit()
        return run


@pytest.mark.asyncio
async def test_parallel_create_allows_one_active_run(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    first, second = await asyncio.gather(
        _attempt_create(pg_factory), _attempt_create(pg_factory)
    )
    assert (first is None) ^ (second is None)


@pytest.mark.asyncio
async def test_reclaim_with_intent_requires_operator(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    await _create(pg_factory)
    now = datetime.now(UTC)
    async with pg_factory() as session:
        run = await claim_next_run(
            session, now=now, lease_seconds=60, pilot_enabled=True
        )
        assert run is not None
        await prepare_action_intent(
            session,
            run=run,
            expected_fence=run.fence,
            step_key="request",
            action_type=SupplierBotActionType.send_text,
            payload={"text": "/price"},
        )
        await session.commit()
        run_id = run.id

    async with pg_factory() as session:
        await session.execute(
            update(SupplierBotRun)
            .where(SupplierBotRun.id == run_id)
            .values(lease_until=now - timedelta(seconds=1))
        )
        await session.commit()
    async with pg_factory() as session:
        claimed = await claim_next_run(
            session, now=datetime.now(UTC), lease_seconds=60, pilot_enabled=True
        )
        assert claimed is None
        await session.commit()
    async with pg_factory() as session:
        run = await session.get(SupplierBotRun, run_id)
        action = (
            await session.execute(
                select(SupplierBotAction).where(SupplierBotAction.run_id == run_id)
            )
        ).scalar_one()
        assert run is not None
        assert run.state == SupplierBotRunState.requires_operator
        assert run.fence == 2
        assert action.state == SupplierBotActionState.unknown


@pytest.mark.asyncio
async def test_stale_fence_cannot_change_reclaimed_run(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    run = await _create(pg_factory)
    async with pg_factory() as session:
        claimed = await claim_next_run(
            session, now=datetime.now(UTC), lease_seconds=60, pilot_enabled=True
        )
        assert claimed is not None
        await session.commit()
    async with pg_factory() as session:
        await session.execute(
            update(SupplierBotRun)
            .where(SupplierBotRun.id == run.id)
            .values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    async with pg_factory() as session:
        reclaimed = await claim_next_run(
            session, now=datetime.now(UTC), lease_seconds=60, pilot_enabled=True
        )
        assert reclaimed is not None
        assert reclaimed.fence == 2
        await session.commit()
    async with pg_factory() as session:
        current = await session.get(SupplierBotRun, run.id)
        assert current is not None
        stale_action = SupplierBotAction(
            run_id=current.id,
            step_key="request",
            action_type=SupplierBotActionType.send_text,
            payload_json={"text": "/price"},
        )
        with pytest.raises(LeaseLostError):
            await mark_action_unknown(
                session,
                action=stale_action,
                run=current,
                expected_fence=1,
            )
        await session.rollback()
    async with pg_factory() as session:
        current = await session.get(SupplierBotRun, run.id)
        assert current is not None
        assert current.fence == 2
        assert current.state == SupplierBotRunState.running
        assert current.operator_reason is None


@pytest.mark.asyncio
async def test_run_without_peer_does_not_block_claim(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    scenario = parse_scenario(
        {
            "version": "v1",
            "actions": [{"type": "send_text", "key": "request", "text": "/price"}],
        }
    )
    now = datetime.now(UTC)
    async with pg_factory() as session:
        peerless = SupplierBotSource(
            source_key="no_peer",
            backend_supplier_id=2,
            scenario_version="v1",
            scenario_hash=scenario_hash(scenario),
            scenario_json=scenario.model_dump(mode="json"),
            consent_ref="test-consent",
            approved_by="test-owner",
            approved_at=now,
            enabled=True,
        )
        session.add(peerless)
        await session.flush()
        session.add(
            SupplierBotRun(
                source_id=peerless.id,
                scenario_hash=peerless.scenario_hash,
                deadline=now + timedelta(hours=1),
                next_attempt_at=now - timedelta(seconds=1),
                created_at=now - timedelta(minutes=2),
            )
        )
        peered = SupplierBotSource(
            source_key="with_peer",
            backend_supplier_id=3,
            bot_peer_id=77,
            scenario_version="v1",
            scenario_hash=scenario_hash(scenario),
            scenario_json=scenario.model_dump(mode="json"),
            consent_ref="test-consent",
            approved_by="test-owner",
            approved_at=now,
            enabled=True,
        )
        session.add(peered)
        await session.flush()
        ready = SupplierBotRun(
            source_id=peered.id,
            scenario_hash=peered.scenario_hash,
            deadline=now + timedelta(hours=1),
            next_attempt_at=now - timedelta(seconds=1),
            created_at=now - timedelta(minutes=1),
        )
        session.add(ready)
        await session.commit()
        ready_id = ready.id

    async with pg_factory() as session:
        claimed = await claim_next_run(
            session, now=now, lease_seconds=60, pilot_enabled=True
        )
        assert claimed is not None
        assert claimed.id == ready_id
        await session.commit()


@pytest.mark.asyncio
async def test_cancel_stops_active_run_and_marks_intent_unknown(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        await _seed_source(session)
    run = await _create(pg_factory)
    now = datetime.now(UTC)
    async with pg_factory() as session:
        claimed = await claim_next_run(
            session, now=now, lease_seconds=60, pilot_enabled=True
        )
        assert claimed is not None
        await prepare_action_intent(
            session,
            run=claimed,
            expected_fence=claimed.fence,
            step_key="request",
            action_type=SupplierBotActionType.send_text,
            payload={"text": "/price"},
        )
        await session.commit()

    async with pg_factory() as session:
        cancelled = await cancel_run(session, run_id=run.id)
        assert cancelled.state == SupplierBotRunState.cancelled
        assert cancelled.fence == 2
        await session.commit()
    async with pg_factory() as session:
        action = (
            await session.execute(
                select(SupplierBotAction).where(SupplierBotAction.run_id == run.id)
            )
        ).scalar_one()
        assert action.state == SupplierBotActionState.unknown
        with pytest.raises(RunNotActiveError):
            await cancel_run(session, run_id=run.id)
        with pytest.raises(RunNotFoundError):
            await cancel_run(session, run_id=uuid4())


@pytest.mark.asyncio
async def test_locked_snapshot_stays_visible_and_pending(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        source = await _seed_source(session)
        run = await create_run(
            session,
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
        run.state = SupplierBotRunState.completed
        session.add(
            SupplierBotOutbox(
                source_id=source.id,
                run_id=run.id,
                source_revision="revision-locked",
                snapshot_json={"raw_text": "price"},
            )
        )
        await session.commit()

    async with pg_factory() as holder:
        await holder.execute(
            select(SupplierBotOutbox).with_for_update()
        )
        async with pg_factory() as reader:
            rows = await list_snapshots(
                reader, source_key="supplier_one", after_id=0, limit=10
            )
            assert len(rows) == 1
            assert rows[0].delivery_state.value == "pending"
        await holder.rollback()


@pytest.mark.asyncio
async def test_ack_ignores_snapshot_of_unfinished_run(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        source = await _seed_source(session)
        run = await create_run(
            session,
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
        session.add(
            SupplierBotOutbox(
                source_id=source.id,
                run_id=run.id,
                source_revision="revision-open",
                snapshot_json={"raw_text": "price"},
            )
        )
        await session.commit()
    async with pg_factory() as session:
        assert not await acknowledge_snapshot(
            session,
            source_key="supplier_one",
            source_revision="revision-open",
            now=datetime.now(UTC),
        )
        assert (
            await list_snapshots(
                session, source_key="supplier_one", after_id=0, limit=10
            )
            == []
        )
