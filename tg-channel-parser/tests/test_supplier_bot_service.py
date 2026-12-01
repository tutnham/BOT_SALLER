"""Supplier-bot service rules that do not need PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.models import SupplierBotSource
from app.supplier_bot.scenario import parse_scenario, scenario_hash
from app.supplier_bot.service import (
    ActiveRunExistsError,
    FeedExecutorForbiddenError,
    ScenarioMismatchError,
    ScenarioTooLongError,
    claim_feed_run,
    claim_next_run,
    create_run,
    is_active_run_violation,
)


def _source(**overrides: object) -> SupplierBotSource:
    scenario = parse_scenario(
        {
            "version": "v1",
            "actions": [{"type": "send_text", "key": "request", "text": "/price"}],
        }
    )
    values: dict[str, object] = {
        "id": 1,
        "source_key": "supplier_one",
        "backend_supplier_id": 1,
        "bot_peer_id": 5,
        "scenario_version": "v1",
        "scenario_hash": scenario_hash(scenario),
        "scenario_json": scenario.model_dump(mode="json"),
        "consent_ref": "consent",
        "approved_by": "owner",
        "approved_at": datetime.now(UTC),
        "enabled": True,
    }
    values.update(overrides)
    return SupplierBotSource(**values)


class _Result:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value


class _Session:
    def __init__(self, source: SupplierBotSource, active: object = None) -> None:
        self.source = source
        self.active = active
        self.calls = 0
        self.flushed = False

    async def execute(self, _stmt: object) -> _Result:
        self.calls += 1
        if self.calls == 1:
            return _Result(self.source)
        return _Result(self.active)

    def add(self, _obj: object) -> None:
        return None

    async def flush(self) -> None:
        self.flushed = True

    async def rollback(self) -> None:
        raise AssertionError("service must not rollback")


def test_other_integrity_error_is_not_an_active_run() -> None:
    exc = IntegrityError("INSERT", {}, Exception("fk_supplier"))
    assert not is_active_run_violation(exc)
    named = IntegrityError(
        "INSERT",
        {},
        Exception("uq_supplier_bot_runs_one_active"),
    )
    assert is_active_run_violation(named)


@pytest.mark.asyncio
async def test_claim_does_nothing_when_pilot_is_off() -> None:
    session = AsyncMock()
    claimed = await claim_next_run(
        session,
        now=datetime.now(UTC),
        lease_seconds=60,
        pilot_enabled=False,
    )
    assert claimed is None
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_create_run_rejects_version_mismatch_and_too_many_actions() -> None:
    mismatch = _Session(_source(scenario_version="v9"))
    with pytest.raises(ScenarioMismatchError):
        await create_run(
            mismatch,  # type: ignore[arg-type]
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
    too_long = _Session(_source())
    with pytest.raises(ScenarioTooLongError):
        await create_run(
            too_long,  # type: ignore[arg-type]
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=0,
            pilot_enabled=True,
        )


@pytest.mark.asyncio
async def test_create_run_reports_existing_active_run() -> None:
    session = _Session(_source(), active=99)
    with pytest.raises(ActiveRunExistsError):
        await create_run(
            session,  # type: ignore[arg-type]
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
    assert session.flushed is False


@pytest.mark.asyncio
async def test_create_run_rejects_broadcast_feed() -> None:
    session = _Session(_source(feed_mode="broadcast_feed"))
    with pytest.raises(FeedExecutorForbiddenError):
        await create_run(
            session,  # type: ignore[arg-type]
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )


@pytest.mark.asyncio
async def test_claim_feed_does_nothing_when_feed_is_off() -> None:
    session = AsyncMock()
    claimed = await claim_feed_run(
        session,
        now=datetime.now(UTC),
        lease_seconds=60,
        feed_enabled=False,
    )
    assert claimed is None
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_create_run_reraises_unrelated_integrity_error() -> None:
    class FlushFails(_Session):
        async def flush(self) -> None:
            raise IntegrityError("INSERT", {}, Exception("fk_supplier"))

    session = FlushFails(_source())
    with pytest.raises(IntegrityError):
        await create_run(
            session,  # type: ignore[arg-type]
            source_key="supplier_one",
            dry_run=True,
            timeout_seconds=300,
            max_actions=12,
            pilot_enabled=True,
        )
