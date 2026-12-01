"""Durable supplier-bot run lifecycle; no Telegram I/O."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from secrets import randbits
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    SupplierBotAction,
    SupplierBotActionState,
    SupplierBotActionType,
    SupplierBotDeliveryState,
    SupplierBotOutbox,
    SupplierBotRun,
    SupplierBotRunState,
    SupplierBotSource,
)
from app.supplier_bot.scenario import (
    SupplierBotScenario,
    parse_scenario,
    scenario_hash,
)

_ACTIVE_STATES = (
    SupplierBotRunState.pending,
    SupplierBotRunState.running,
    SupplierBotRunState.waiting_response,
)
_LEASED_STATES = (
    SupplierBotRunState.running,
    SupplierBotRunState.waiting_response,
)
_ACTIVE_RUN_CONSTRAINT = "uq_supplier_bot_runs_one_active"
_UNKNOWN_OPERATOR_REASON = (
    "Проверьте диалог вручную: автоматический повтор запрещён."
)


class SupplierBotError(Exception):
    code = "supplier_bot_error"


class PilotDisabledError(SupplierBotError):
    code = "pilot_disabled"


class SourceNotFoundError(SupplierBotError):
    code = "source_not_found"


class SourceNotApprovedError(SupplierBotError):
    code = "source_not_approved"


class SourceDisabledError(SupplierBotError):
    code = "source_disabled"


class ScenarioMismatchError(SupplierBotError):
    code = "scenario_mismatch"


class ScenarioTooLongError(SupplierBotError):
    code = "scenario_too_long"


class ActiveRunExistsError(SupplierBotError):
    code = "active_run_exists"


class RunNotFoundError(SupplierBotError):
    code = "run_not_found"


class RunNotActiveError(SupplierBotError):
    code = "run_not_active"


class LeaseLostError(SupplierBotError):
    code = "lease_lost"


class ActionAlreadyAttemptedError(SupplierBotError):
    code = "action_already_attempted"


class FeedExecutorForbiddenError(SupplierBotError):
    code = "feed_source_has_no_executor"


class FeedDisabledError(SupplierBotError):
    code = "feed_disabled"


class PeerUnresolvedError(SupplierBotError):
    code = "peer_unresolved"


class DuplicateSourceError(SupplierBotError):
    code = "source_conflict"


def _constraint_named(exc: IntegrityError, name: str) -> bool:
    orig = exc.orig
    if getattr(orig, "constraint_name", None) == name:
        return True
    diag = getattr(orig, "diag", None)
    if getattr(diag, "constraint_name", None) == name:
        return True
    return name in str(orig)


def is_active_run_violation(exc: IntegrityError) -> bool:
    return _constraint_named(exc, _ACTIVE_RUN_CONSTRAINT)


def is_feed_day_violation(exc: IntegrityError) -> bool:
    return _constraint_named(exc, "uq_supplier_bot_runs_feed_day")


def is_snapshot_revision_violation(exc: IntegrityError) -> bool:
    return _constraint_named(exc, "uq_supplier_bot_snapshot_revision")


def is_source_conflict(exc: IntegrityError) -> bool:
    text = str(exc.orig)
    return any(
        name in text
        for name in (
            "supplier_bot_sources_source_key_key",
            "supplier_bot_sources_backend_supplier_id_key",
            "uq_supplier_bot_sources_supplier_active",
            "supplier_bot_sources_bot_peer_id_key",
            "source_key",
            "backend_supplier_id",
            "bot_peer_id",
        )
    )


def _approved_source(source: SupplierBotSource) -> None:
    if (
        not source.bot_peer_id
        or not source.approved_at
        or not source.approved_by
    ):
        raise SourceNotApprovedError()


def _validated_scenario(
    source: SupplierBotSource, max_actions: int
) -> SupplierBotScenario:
    scenario = parse_scenario(source.scenario_json)
    if scenario.version != source.scenario_version:
        raise ScenarioMismatchError()
    if len(scenario.actions) > max_actions:
        raise ScenarioTooLongError()
    if scenario_hash(scenario) != source.scenario_hash:
        raise ScenarioMismatchError()
    return scenario


async def _db_now(session: AsyncSession) -> datetime:
    value = (await session.execute(select(func.now()))).scalar_one()
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


async def _intent_actions(
    session: AsyncSession, run_id: UUID
) -> list[SupplierBotAction]:
    result = await session.execute(
        select(SupplierBotAction).where(
            SupplierBotAction.run_id == run_id,
            SupplierBotAction.state == SupplierBotActionState.intent,
        )
    )
    return list(result.scalars().all())


def _mark_intents_unknown(actions: list[SupplierBotAction], error_code: str) -> None:
    for action in actions:
        action.state = SupplierBotActionState.unknown
        action.error_code = error_code


async def _require_leased_run(
    session: AsyncSession, run_id: UUID, expected_fence: int
) -> SupplierBotRun:
    result = await session.execute(
        select(SupplierBotRun)
        .where(
            SupplierBotRun.id == run_id,
            SupplierBotRun.fence == expected_fence,
            SupplierBotRun.lease_until > func.now(),
            SupplierBotRun.state.in_(_LEASED_STATES),
        )
        .with_for_update()
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise LeaseLostError()
    source = await session.get(SupplierBotSource, run.source_id)
    if source is None or not source.enabled:
        raise SourceDisabledError()
    return run


async def create_run(
    session: AsyncSession,
    *,
    source_key: str,
    dry_run: bool,
    timeout_seconds: int,
    max_actions: int,
    pilot_enabled: bool,
    now: datetime | None = None,
) -> SupplierBotRun:
    if not pilot_enabled:
        raise PilotDisabledError()
    now = now or datetime.now(UTC)
    result = await session.execute(
        select(SupplierBotSource)
        .where(SupplierBotSource.source_key == source_key)
        .with_for_update()
    )
    source = result.scalar_one_or_none()
    if source is None:
        raise SourceNotFoundError()
    _approved_source(source)
    if not source.enabled:
        raise SourceDisabledError()
    if source.feed_mode == "broadcast_feed":
        raise FeedExecutorForbiddenError()
    _validated_scenario(source, max_actions)
    active = await session.execute(
        select(SupplierBotRun.id).where(
            SupplierBotRun.source_id == source.id,
            SupplierBotRun.state.in_(_ACTIVE_STATES),
        )
    )
    if active.scalar_one_or_none() is not None:
        raise ActiveRunExistsError()

    run = SupplierBotRun(
        id=uuid4(),
        source_id=source.id,
        scenario_hash=source.scenario_hash,
        dry_run=dry_run,
        deadline=now + timedelta(seconds=timeout_seconds),
        next_attempt_at=now,
    )
    session.add(run)
    try:
        await session.flush()
    except IntegrityError as exc:
        if is_active_run_violation(exc):
            raise ActiveRunExistsError() from exc
        raise
    return run


async def expire_stale_runs(session: AsyncSession, *, now: datetime) -> int:
    result = await session.execute(
        select(SupplierBotRun)
        .join(SupplierBotSource, SupplierBotSource.id == SupplierBotRun.source_id)
        .where(
            SupplierBotSource.feed_mode == "command_pilot",
            SupplierBotRun.state.in_(_ACTIVE_STATES),
            or_(
                SupplierBotRun.state == SupplierBotRunState.pending,
                SupplierBotRun.lease_until <= now,
            ),
            SupplierBotRun.deadline <= now,
        )
        .with_for_update(of=SupplierBotRun, skip_locked=True)
    )
    expired = 0
    for run in result.scalars().all():
        intents = await _intent_actions(session, run.id)
        if not intents:
            run.state = SupplierBotRunState.timed_out
            run.error_code = "deadline_exceeded"
        else:
            _mark_intents_unknown(intents, "deadline_after_intent")
            run.state = SupplierBotRunState.requires_operator
            run.error_code = "unknown_action_result"
            run.operator_reason = _UNKNOWN_OPERATOR_REASON
        run.lease_until = None
        run.finished_at = now
        expired += 1
    return expired


async def claim_next_run(
    session: AsyncSession,
    *,
    now: datetime,
    lease_seconds: int,
    pilot_enabled: bool,
) -> SupplierBotRun | None:
    if not pilot_enabled:
        return None
    result = await session.execute(
        select(SupplierBotRun)
        .join(SupplierBotSource, SupplierBotSource.id == SupplierBotRun.source_id)
        .where(
            SupplierBotSource.feed_mode == "command_pilot",
            SupplierBotSource.enabled.is_(True),
            SupplierBotSource.bot_peer_id.is_not(None),
            SupplierBotRun.deadline > now,
            SupplierBotRun.next_attempt_at <= now,
            or_(
                SupplierBotRun.state == SupplierBotRunState.pending,
                and_(
                    SupplierBotRun.state.in_(_LEASED_STATES),
                    SupplierBotRun.lease_until.is_not(None),
                    SupplierBotRun.lease_until <= now,
                ),
            ),
        )
        .order_by(SupplierBotRun.created_at.asc())
        .limit(1)
        .with_for_update(of=SupplierBotRun, skip_locked=True)
    )
    run = result.scalar_one_or_none()
    if run is None:
        return None
    source = await session.get(SupplierBotSource, run.source_id)
    if source is None or not source.enabled or source.bot_peer_id is None:
        return None
    intents = await _intent_actions(session, run.id)
    if intents:
        _mark_intents_unknown(intents, "lease_expired_after_intent")
        run.state = SupplierBotRunState.requires_operator
        run.error_code = "unknown_action_result"
        run.operator_reason = _UNKNOWN_OPERATOR_REASON
        run.fence += 1
        run.lease_until = None
        run.finished_at = now
        await session.flush()
        return None
    db_now = await _db_now(session)
    run.fence += 1
    run.state = SupplierBotRunState.running
    run.lease_until = db_now + timedelta(seconds=lease_seconds)
    run.started_at = run.started_at or db_now
    await session.flush()
    return run


async def claim_feed_run(
    session: AsyncSession,
    *,
    now: datetime,
    lease_seconds: int,
    feed_enabled: bool,
) -> SupplierBotRun | None:
    if not feed_enabled:
        return None
    result = await session.execute(
        select(SupplierBotRun)
        .join(SupplierBotSource, SupplierBotSource.id == SupplierBotRun.source_id)
        .where(
            SupplierBotSource.feed_mode == "broadcast_feed",
            SupplierBotSource.enabled.is_(True),
            SupplierBotSource.archived_at.is_(None),
            SupplierBotSource.bot_peer_id.is_not(None),
            or_(
                SupplierBotRun.state == SupplierBotRunState.pending,
                and_(
                    SupplierBotRun.state == SupplierBotRunState.running,
                    or_(
                        SupplierBotRun.lease_until.is_(None),
                        SupplierBotRun.lease_until <= now,
                    ),
                ),
            ),
        )
        .order_by(SupplierBotRun.created_at.asc())
        .limit(1)
        .with_for_update(of=SupplierBotRun, skip_locked=True)
    )
    run = result.scalar_one_or_none()
    if run is None:
        return None
    intents = await _intent_actions(session, run.id)
    if intents:
        _mark_intents_unknown(intents, "feed_action_forbidden")
        run.state = SupplierBotRunState.requires_operator
        run.error_code = "ambiguous"
        run.operator_reason = _UNKNOWN_OPERATOR_REASON
        run.fence += 1
        run.lease_until = None
        run.finished_at = now
        await session.flush()
        return None
    db_now = await _db_now(session)
    run.fence += 1
    run.state = SupplierBotRunState.running
    run.lease_until = db_now + timedelta(seconds=lease_seconds)
    run.started_at = run.started_at or db_now
    await session.flush()
    return run


async def publish_feed_snapshot(
    session: AsyncSession,
    *,
    run_id: UUID,
    expected_fence: int,
    snapshot_json: dict[str, Any],
    file_refs: list[dict[str, Any]],
) -> SupplierBotOutbox:
    owned = await _require_leased_run(session, run_id, expected_fence)
    revision = str(snapshot_json["source_revision"])
    row = SupplierBotOutbox(
        source_id=owned.source_id,
        run_id=owned.id,
        source_revision=revision,
        snapshot_json=snapshot_json,
        file_refs=file_refs,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError as exc:
        if not is_snapshot_revision_violation(exc):
            raise
        found = await session.execute(
            select(SupplierBotOutbox).where(
                SupplierBotOutbox.source_id == owned.source_id,
                SupplierBotOutbox.source_revision == revision,
            )
        )
        row = found.scalar_one()
    owned.state = SupplierBotRunState.completed
    owned.error_code = None
    owned.lease_until = None
    owned.finished_at = await _db_now(session)
    await session.flush()
    return row


async def prepare_action_intent(
    session: AsyncSession,
    *,
    run: SupplierBotRun,
    expected_fence: int,
    step_key: str,
    action_type: SupplierBotActionType,
    payload: dict[str, Any],
    random_id: int | None = None,
) -> SupplierBotAction:
    owned = await _require_leased_run(session, run.id, expected_fence)
    existing = await session.execute(
        select(SupplierBotAction).where(
            SupplierBotAction.run_id == owned.id,
            SupplierBotAction.step_key == step_key,
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise ActionAlreadyAttemptedError()
    action = SupplierBotAction(
        run_id=owned.id,
        step_key=step_key,
        action_type=action_type,
        payload_json=payload,
        state=SupplierBotActionState.intent,
        random_id=random_id or randbits(63),
        attempts=1,
    )
    session.add(action)
    await session.flush()
    return action


async def mark_action_unknown(
    session: AsyncSession,
    *,
    action: SupplierBotAction,
    run: SupplierBotRun,
    expected_fence: int,
) -> None:
    if action.run_id != run.id:
        raise SupplierBotError()
    owned = await _require_leased_run(session, run.id, expected_fence)
    action.state = SupplierBotActionState.unknown
    action.error_code = "action_result_unknown"
    owned.state = SupplierBotRunState.requires_operator
    owned.error_code = "action_result_unknown"
    owned.operator_reason = _UNKNOWN_OPERATOR_REASON
    owned.lease_until = None
    owned.finished_at = await _db_now(session)
    await session.flush()


async def cancel_run(session: AsyncSession, *, run_id: UUID) -> SupplierBotRun:
    result = await session.execute(
        select(SupplierBotRun)
        .where(SupplierBotRun.id == run_id)
        .with_for_update()
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise RunNotFoundError()
    if run.state not in _ACTIVE_STATES:
        raise RunNotActiveError()
    _mark_intents_unknown(
        await _intent_actions(session, run.id), "cancelled_after_intent"
    )
    run.state = SupplierBotRunState.cancelled
    run.error_code = "cancelled"
    run.fence += 1
    run.lease_until = None
    run.finished_at = await _db_now(session)
    await session.flush()
    return run


async def list_snapshots(
    session: AsyncSession,
    *,
    source_key: str,
    after_id: int,
    limit: int,
) -> list[SupplierBotOutbox]:
    source_result = await session.execute(
        select(SupplierBotSource.id).where(SupplierBotSource.source_key == source_key)
    )
    source_id = source_result.scalar_one_or_none()
    if source_id is None:
        return []
    result = await session.execute(
        select(SupplierBotOutbox)
        .where(
            SupplierBotOutbox.source_id == source_id,
            SupplierBotOutbox.id > after_id,
            SupplierBotOutbox.run_id.in_(
                select(SupplierBotRun.id).where(
                    SupplierBotRun.state == SupplierBotRunState.completed
                )
            ),
        )
        .order_by(SupplierBotOutbox.id.asc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def acknowledge_snapshot(
    session: AsyncSession,
    *,
    source_key: str,
    source_revision: str,
    now: datetime,
) -> bool:
    result = await session.execute(
        select(SupplierBotOutbox)
        .join(SupplierBotSource, SupplierBotSource.id == SupplierBotOutbox.source_id)
        .join(SupplierBotRun, SupplierBotRun.id == SupplierBotOutbox.run_id)
        .where(
            SupplierBotSource.source_key == source_key,
            SupplierBotOutbox.source_revision == source_revision,
            SupplierBotRun.state == SupplierBotRunState.completed,
        )
        .with_for_update(of=SupplierBotOutbox)
    )
    row = result.scalar_one_or_none()
    if row is None:
        return False
    if row.acknowledged_at is None:
        row.delivery_state = SupplierBotDeliveryState.acknowledged
        row.acknowledged_at = now
        await session.flush()
    return True
