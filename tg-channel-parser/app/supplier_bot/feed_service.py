"""Database operations for the passive supplier-bot feed. No Telegram I/O."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import (
    ParserRuntimeHeartbeat,
    SupplierBotEvent,
    SupplierBotOutbox,
    SupplierBotRun,
    SupplierBotRunState,
    SupplierBotSource,
)
from app.supplier_bot.feed import (
    FeedAssembly,
    FeedFile,
    FeedMessage,
    assemble_feed,
    business_date_of,
    event_revision_key,
    feed_deadline,
    operator_diagnostics,
)
from app.supplier_bot.scenario import FeedSpec, parse_scenario, scenario_hash
from app.supplier_bot.service import (
    DuplicateSourceError,
    FeedDisabledError,
    PeerUnresolvedError,
    ScenarioMismatchError,
    SourceNotApprovedError,
    SourceNotFoundError,
    _db_now,
    is_feed_day_violation,
    is_source_conflict,
)

_ACTIVE = (
    SupplierBotRunState.pending,
    SupplierBotRunState.running,
    SupplierBotRunState.waiting_response,
)
_TERMINAL = (
    SupplierBotRunState.completed,
    SupplierBotRunState.failed,
    SupplierBotRunState.timed_out,
    SupplierBotRunState.requires_operator,
    SupplierBotRunState.cancelled,
)


def build_feed_scenario(
    version: str,
    feed_raw: dict[str, Any],
    settings: Settings,
) -> Any:
    filled = dict(feed_raw)
    filled.setdefault("expected_daily_time", settings.supplier_bot_feed_snapshot_time)
    filled.setdefault("window_minutes", settings.supplier_bot_feed_window_minutes)
    filled.setdefault(
        "quiet_period_seconds", settings.supplier_bot_feed_quiet_period_seconds
    )
    spec = FeedSpec.model_validate(filled)
    return parse_scenario(
        {
            "version": version,
            "purpose": "broadcast_feed",
            "actions": [],
            "feed": spec.model_dump(mode="json"),
        }
    )


async def _lock_source(session: AsyncSession, source_key: str) -> SupplierBotSource:
    result = await session.execute(
        select(SupplierBotSource)
        .where(SupplierBotSource.source_key == source_key)
        .with_for_update()
    )
    source = result.scalar_one_or_none()
    if source is None or source.feed_mode != "broadcast_feed":
        raise SourceNotFoundError()
    return source


async def create_feed_source(
    session: AsyncSession,
    *,
    source_key: str,
    bot_username: str | None,
    bot_peer_id: int | None,
    backend_supplier_id: int,
    scenario_version: str,
    feed_raw: dict[str, Any],
    consent_ref: str,
    approved_by: str,
    approved_at: datetime,
    enabled: bool,
    settings: Settings,
) -> SupplierBotSource:
    if enabled:
        raise PeerUnresolvedError()
    if not approved_by.strip():
        raise SourceNotApprovedError()
    consent_ref = consent_ref.strip() or "operator"
    username = bot_username.lstrip("@") if bot_username else None
    if not username and bot_peer_id is None:
        raise SourceNotApprovedError()
    scenario = build_feed_scenario(scenario_version, feed_raw, settings)
    source = SupplierBotSource(
        source_key=source_key,
        backend_supplier_id=backend_supplier_id,
        bot_username=username,
        bot_peer_id=bot_peer_id,
        scenario_version=scenario.version,
        scenario_hash=scenario_hash(scenario),
        scenario_json=scenario.model_dump(mode="json"),
        consent_ref=consent_ref.strip(),
        approved_by=approved_by.strip(),
        approved_at=approved_at,
        enabled=False,
        feed_mode="broadcast_feed",
        peer_resolve_state="idle",
    )
    try:
        async with session.begin_nested():
            session.add(source)
            await session.flush()
    except IntegrityError as exc:
        if is_source_conflict(exc):
            raise DuplicateSourceError() from exc
        raise
    return source


async def list_feed_sources(session: AsyncSession) -> list[SupplierBotSource]:
    result = await session.execute(
        select(SupplierBotSource)
        .where(SupplierBotSource.feed_mode == "broadcast_feed")
        .order_by(SupplierBotSource.id.asc())
        .limit(200)
    )
    return list(result.scalars().all())


async def get_feed_source(session: AsyncSession, source_key: str) -> SupplierBotSource:
    result = await session.execute(
        select(SupplierBotSource).where(SupplierBotSource.source_key == source_key)
    )
    source = result.scalar_one_or_none()
    if source is None or source.feed_mode != "broadcast_feed":
        raise SourceNotFoundError()
    return source


async def patch_feed_source(
    session: AsyncSession,
    *,
    source_key: str,
    enabled: bool | None,
    feed_raw: dict[str, Any] | None,
    scenario_version: str | None,
    archive: bool | None,
    settings: Settings,
    backend_supplier_id: int | None = None,
) -> SupplierBotSource:
    source = await _lock_source(session, source_key)
    now = await _db_now(session)
    if (
        backend_supplier_id is not None
        and backend_supplier_id != source.backend_supplier_id
    ):
        previous = source.backend_supplier_id
        source.backend_supplier_id = backend_supplier_id
        try:
            async with session.begin_nested():
                await session.flush()
        except IntegrityError as exc:
            source.backend_supplier_id = previous
            if is_source_conflict(exc):
                raise DuplicateSourceError() from exc
            raise
    if archive is True:
        source.archived_at = now
        source.enabled = False
    elif archive is False:
        source.archived_at = None
    if feed_raw is not None:
        scenario = build_feed_scenario(
            scenario_version or source.scenario_version,
            feed_raw,
            settings,
        )
        source.scenario_version = scenario.version
        source.scenario_hash = scenario_hash(scenario)
        source.scenario_json = scenario.model_dump(mode="json")
    if enabled is True:
        if (
            source.archived_at is not None
            or source.peer_resolve_state != "resolved"
            or source.bot_peer_id is None
            or not source.approved_by
        ):
            raise PeerUnresolvedError()
        source.enabled = True
    elif enabled is False:
        source.enabled = False
    await session.flush()
    return source


async def request_peer_resolve(session: AsyncSession, source_key: str) -> SupplierBotSource:
    source = await _lock_source(session, source_key)
    if source.archived_at is not None:
        raise SourceNotApprovedError()
    if not source.bot_username and source.bot_peer_id is None:
        raise SourceNotApprovedError()
    source.peer_resolve_state = "pending"
    source.peer_resolve_error = None
    await session.flush()
    return source


async def ensure_feed_run(
    session: AsyncSession,
    source: SupplierBotSource,
    business_date: date,
    now: datetime,
) -> SupplierBotRun:
    existing = await session.execute(
        select(SupplierBotRun)
        .where(
            SupplierBotRun.source_id == source.id,
            SupplierBotRun.business_date == business_date,
        )
        .with_for_update()
    )
    found = existing.scalar_one_or_none()
    if found is not None:
        return found
    scenario = parse_scenario(source.scenario_json)
    if scenario.feed is None or scenario_hash(scenario) != source.scenario_hash:
        raise ScenarioMismatchError()
    run = SupplierBotRun(
        id=uuid4(),
        source_id=source.id,
        scenario_hash=source.scenario_hash,
        dry_run=False,
        deadline=feed_deadline(scenario.feed, business_date),
        next_attempt_at=now,
        business_date=business_date,
        state=SupplierBotRunState.pending,
    )
    try:
        async with session.begin_nested():
            session.add(run)
            await session.flush()
    except IntegrityError as exc:
        if not is_feed_day_violation(exc):
            raise
        again = await session.execute(
            select(SupplierBotRun).where(
                SupplierBotRun.source_id == source.id,
                SupplierBotRun.business_date == business_date,
            )
        )
        return again.scalar_one()
    return run


async def append_feed_event(
    session: AsyncSession,
    *,
    run: SupplierBotRun,
    chat_id: int,
    message: FeedMessage,
    now: datetime,
) -> None:
    metadata: dict[str, Any] = {
        "content_type": message.content_type,
        "deleted": message.deleted,
    }
    if message.files:
        stored = message.files[0]
        metadata.update(
            {
                "sha256": stored.sha256,
                "ext": stored.ext,
                "size_bytes": stored.size_bytes,
                "downloaded_at": stored.downloaded_at.astimezone(UTC).isoformat(),
            }
        )
    if message.file_error:
        metadata["file_error"] = message.file_error
    event = SupplierBotEvent(
        run_id=run.id,
        chat_id=chat_id,
        message_id=message.message_id,
        revision_key=event_revision_key(
            message_id=message.message_id,
            message_at=message.message_at,
            edited_at=message.edited_at,
            deleted=message.deleted,
        ),
        outgoing=False,
        grouped_id=message.grouped_id,
        raw_text=None if message.deleted else message.text,
        raw_metadata=metadata,
        message_at=message.message_at,
        edited_at=message.edited_at,
        fetched_at=now,
    )
    try:
        async with session.begin_nested():
            session.add(event)
            await session.flush()
    except IntegrityError as exc:
        if "uq_supplier_bot_event_revision" not in str(exc.orig):
            raise
        return
    if run.state == SupplierBotRunState.completed:
        run.state = SupplierBotRunState.running
        run.finished_at = None
        run.lease_until = None
        run.next_attempt_at = now
        await session.flush()


def messages_from_events(rows: list[SupplierBotEvent]) -> list[FeedMessage]:
    messages: list[FeedMessage] = []
    for row in rows:
        meta = row.raw_metadata or {}
        files: tuple[FeedFile, ...] = ()
        downloaded = meta.get("downloaded_at")
        sha = meta.get("sha256")
        if isinstance(sha, str) and isinstance(downloaded, str):
            files = (
                FeedFile(
                    sha256=sha,
                    ext=str(meta.get("ext") or "bin"),
                    size_bytes=int(meta.get("size_bytes") or 0),
                    downloaded_at=datetime.fromisoformat(downloaded),
                ),
            )
        messages.append(
            FeedMessage(
                message_id=row.message_id,
                message_at=row.message_at,
                edited_at=row.edited_at,
                deleted=bool(meta.get("deleted")),
                grouped_id=row.grouped_id,
                content_type=str(meta.get("content_type") or "text"),
                text=row.raw_text,
                files=files,
                file_error=meta.get("file_error") if isinstance(meta.get("file_error"), str) else None,
            )
        )
    return messages


async def load_run_messages(session: AsyncSession, run_id: Any) -> list[FeedMessage]:
    result = await session.execute(
        select(SupplierBotEvent)
        .where(SupplierBotEvent.run_id == run_id)
        .order_by(SupplierBotEvent.id.asc())
    )
    return messages_from_events(list(result.scalars().all()))


async def assembly_for_source(
    session: AsyncSession,
    source: SupplierBotSource,
    run: SupplierBotRun | None,
    *,
    collected_at: datetime,
    history_truncated: bool,
    deadline_reached: bool,
) -> FeedAssembly:
    scenario = parse_scenario(source.scenario_json)
    if scenario.feed is None or run is None or run.business_date is None:
        raise ScenarioMismatchError()
    events = await load_run_messages(session, run.id)
    return assemble_feed(
        source_key=source.source_key,
        backend_supplier_id=source.backend_supplier_id,
        scenario_version=source.scenario_version,
        scenario_hash=source.scenario_hash,
        feed=scenario.feed,
        business_date=run.business_date,
        events=events,
        collected_at=collected_at,
        history_truncated=history_truncated,
        deadline_reached=deadline_reached,
    )


async def find_snapshot(
    session: AsyncSession,
    *,
    source_id: int,
    source_revision: str,
) -> SupplierBotOutbox | None:
    result = await session.execute(
        select(SupplierBotOutbox).where(
            SupplierBotOutbox.source_id == source_id,
            SupplierBotOutbox.source_revision == source_revision,
        )
    )
    return result.scalar_one_or_none()


async def request_snapshot(
    session: AsyncSession,
    *,
    source_key: str,
    business_date: date | None,
    force: bool,
    feed_enabled: bool,
    now: datetime,
) -> tuple[str, SupplierBotOutbox | None]:
    if not feed_enabled:
        raise FeedDisabledError()
    source = await _lock_source(session, source_key)
    scenario = parse_scenario(source.scenario_json)
    if scenario.feed is None:
        raise ScenarioMismatchError()
    day = business_date or business_date_of(now, scenario.feed.business_tz)
    run = await ensure_feed_run(session, source, day, now)
    assembly = await assembly_for_source(
        session,
        source,
        run,
        collected_at=now,
        history_truncated=False,
        deadline_reached=now >= run.deadline,
    )
    if (
        not force
        and assembly.status == "ok"
        and assembly.source_revision is not None
    ):
        existing = await find_snapshot(
            session,
            source_id=source.id,
            source_revision=assembly.source_revision,
        )
        if existing is not None:
            return "ready", existing
    source.snapshot_request_date = day
    source.snapshot_force = force
    if run.state in _TERMINAL:
        run.state = SupplierBotRunState.running
        run.finished_at = None
        run.lease_until = None
        run.deadline = max(run.deadline, now + timedelta(minutes=5))
    await session.flush()
    return "pending", None


async def find_source_by_peer(
    session: AsyncSession, peer_id: int
) -> SupplierBotSource | None:
    result = await session.execute(
        select(SupplierBotSource).where(
            SupplierBotSource.feed_mode == "broadcast_feed",
            SupplierBotSource.bot_peer_id == peer_id,
            SupplierBotSource.enabled.is_(True),
            SupplierBotSource.archived_at.is_(None),
        )
    )
    return result.scalar_one_or_none()


async def load_feed_peers(session: AsyncSession) -> list[int]:
    result = await session.execute(
        select(SupplierBotSource.bot_peer_id).where(
            SupplierBotSource.feed_mode == "broadcast_feed",
            SupplierBotSource.enabled.is_(True),
            SupplierBotSource.archived_at.is_(None),
            SupplierBotSource.bot_peer_id.is_not(None),
            SupplierBotSource.peer_resolve_state == "resolved",
        )
    )
    return [int(peer) for peer in result.scalars().all() if peer is not None]


async def load_collectible_sources(session: AsyncSession) -> list[SupplierBotSource]:
    result = await session.execute(
        select(SupplierBotSource).where(
            SupplierBotSource.feed_mode == "broadcast_feed",
            SupplierBotSource.enabled.is_(True),
            SupplierBotSource.archived_at.is_(None),
            SupplierBotSource.peer_resolve_state == "resolved",
            SupplierBotSource.bot_peer_id.is_not(None),
        )
    )
    return list(result.scalars().all())


async def load_pending_resolves(session: AsyncSession) -> list[SupplierBotSource]:
    result = await session.execute(
        select(SupplierBotSource)
        .where(
            SupplierBotSource.feed_mode == "broadcast_feed",
            SupplierBotSource.archived_at.is_(None),
            SupplierBotSource.peer_resolve_state == "pending",
        )
        .with_for_update(skip_locked=True)
    )
    return list(result.scalars().all())


async def record_source_error(
    session: AsyncSession,
    source: SupplierBotSource,
    code: str,
    now: datetime,
) -> None:
    source.error_count = int(source.error_count or 0) + 1
    source.last_error_code = code[:80]
    source.last_error_at = now
    await session.flush()


async def close_feed_run(
    session: AsyncSession,
    run: SupplierBotRun,
    assembly: FeedAssembly,
    now: datetime,
) -> None:
    run.state = SupplierBotRunState.requires_operator
    run.error_code = assembly.status
    run.operator_reason = operator_diagnostics(assembly)
    run.lease_until = None
    run.finished_at = now
    await session.flush()


async def active_run_for_source(
    session: AsyncSession,
    source_id: int,
) -> SupplierBotRun | None:
    result = await session.execute(
        select(SupplierBotRun).where(
            SupplierBotRun.source_id == source_id,
            SupplierBotRun.state.in_(_ACTIVE),
        )
    )
    return result.scalar_one_or_none()


async def feed_state_view(
    session: AsyncSession,
    *,
    source_key: str,
    feed_enabled: bool,
    now: datetime,
) -> dict[str, Any]:
    source = await get_feed_source(session, source_key)
    scenario = parse_scenario(source.scenario_json)
    if scenario.feed is None:
        raise ScenarioMismatchError()
    day = business_date_of(now, scenario.feed.business_tz)
    run_result = await session.execute(
        select(SupplierBotRun).where(
            SupplierBotRun.source_id == source.id,
            SupplierBotRun.business_date == day,
        )
    )
    run = run_result.scalar_one_or_none()
    parts_seen = 0
    oldest: datetime | None = None
    status = "paused"
    if run is not None:
        assembly = await assembly_for_source(
            session,
            source,
            run,
            collected_at=now,
            history_truncated=run.error_code == "ambiguous" and run.step_key == "history_cap",
            deadline_reached=now >= run.deadline,
        )
        parts_seen = assembly.parts_seen
        oldest = assembly.oldest_part_at
        status = assembly.status
        if run.error_code in {"incomplete", "stale", "ambiguous"} and run.state == (
            SupplierBotRunState.requires_operator
        ):
            status = run.error_code
    elif now >= feed_deadline(scenario.feed, day):
        status = "stale"
    else:
        status = "incomplete"
    if (
        not feed_enabled
        or not source.enabled
        or source.archived_at is not None
    ):
        status = "paused"
    snapshot = await session.execute(
        select(SupplierBotOutbox)
        .where(SupplierBotOutbox.source_id == source.id)
        .order_by(SupplierBotOutbox.id.desc())
        .limit(1)
    )
    latest = snapshot.scalar_one_or_none()
    last_snapshot_date = None
    if latest is not None:
        raw_day = latest.snapshot_json.get("business_date")
        if isinstance(raw_day, str):
            last_snapshot_date = raw_day
    heartbeat = await session.execute(
        select(ParserRuntimeHeartbeat.feed_state)
        .order_by(ParserRuntimeHeartbeat.heartbeat_at.desc())
        .limit(1)
    )
    age_seconds = None
    if oldest is not None:
        moment = oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC)
        age_seconds = int((now - moment).total_seconds())
    return {
        "source_key": source.source_key,
        "enabled": source.enabled,
        "feed_mode": source.feed_mode,
        "bot_peer_id": source.bot_peer_id,
        "peer_kind": source.peer_kind,
        "peer_resolve_state": source.peer_resolve_state,
        "last_snapshot_date": last_snapshot_date,
        "last_part_age_seconds": age_seconds,
        "parts_seen": parts_seen,
        "status": status,
        "error_count": source.error_count,
        "last_error_code": source.last_error_code,
        "heartbeat": heartbeat.scalar_one_or_none(),
        "feed_enabled": feed_enabled,
    }
