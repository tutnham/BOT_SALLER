"""Read-only Telegram collection for a supplier broadcast feed."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.models import SupplierBotSource
from app.mtproto.flood_wait import with_flood_wait
from app.services.heartbeat_service import touch_feed_state
from app.storage.local_storage import LocalStorage, guess_ext
from app.supplier_bot.feed import (
    HISTORY_SCAN_CAP,
    FeedFile,
    FeedMessage,
    business_date_of,
    business_day_bounds,
)
from app.supplier_bot.feed_service import (
    active_run_for_source,
    append_feed_event,
    assembly_for_source,
    close_feed_run,
    ensure_feed_run,
    load_collectible_sources,
    load_pending_resolves,
    record_source_error,
)
from app.supplier_bot.scenario import parse_scenario
from app.supplier_bot.service import claim_feed_run, publish_feed_snapshot
from app.utils.hashing import sha256_file

_FORBIDDEN_EXACT = {
    "invoke",
    "read_chat_history",
    "request_callback_answer",
    "set_inline_bot_result",
}


def is_forbidden_call(name: str) -> bool:
    return name.startswith("send_") or name.startswith("click") or name in _FORBIDDEN_EXACT


class NoSend:
    """Delegates reads. Any send or click raises before the inner client runs."""

    def __init__(self, inner: Any) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "forbidden_calls", 0)

    def __getattr__(self, name: str) -> Any:
        if is_forbidden_call(name):
            object.__setattr__(self, "forbidden_calls", self.forbidden_calls + 1)
            raise AssertionError(name)
        return getattr(self._inner, name)


def byte_cap(settings: Settings) -> int:
    return min(
        settings.max_media_bytes,
        settings.supplier_bot_feed_max_file_mb * 1024 * 1024,
    )


def safe_ext(ext: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]", "", ext.lower())[:8]
    return cleaned or "bin"


def storage_key(digest: str, ext: str) -> str:
    return f"supplier-bot/{digest}.{safe_ext(ext)}"


def peer_kind(chat: Any) -> str:
    raw = getattr(chat, "type", None)
    text = str(getattr(raw, "value", raw)).lower()
    if text == "bot":
        return "bot"
    if text == "private":
        return "user"
    return text or "unknown"


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment


def normalize_message(
    message: Any,
    *,
    deleted: bool = False,
    now: datetime,
) -> FeedMessage | None:
    if not deleted and getattr(message, "outgoing", False):
        return None
    message_id = getattr(message, "id", None)
    if message_id is None:
        return None
    raw_date = getattr(message, "date", None)
    message_at = _aware(raw_date) if isinstance(raw_date, datetime) else now
    raw_edit = getattr(message, "edit_date", None)
    edited_at = _aware(raw_edit) if isinstance(raw_edit, datetime) else None
    grouped = getattr(message, "media_group_id", None)
    if grouped is None:
        grouped = getattr(message, "grouped_id", None)
    if deleted:
        content_type = "text"
    elif grouped is not None:
        content_type = "media_group"
    elif getattr(message, "document", None) is not None:
        content_type = "document"
    elif getattr(message, "photo", None) is not None:
        content_type = "photo"
    else:
        content_type = "text"
    text = getattr(message, "text", None) or getattr(message, "caption", None)
    return FeedMessage(
        message_id=int(message_id),
        message_at=message_at,
        edited_at=edited_at,
        deleted=deleted,
        grouped_id=int(grouped) if grouped is not None else None,
        content_type=content_type,
        text=None if deleted or not isinstance(text, str) else text,
    )


def _declared_size(message: Any) -> int | None:
    document = getattr(message, "document", None)
    if document is not None and getattr(document, "file_size", None) is not None:
        return int(document.file_size)
    photo = getattr(message, "photo", None)
    if isinstance(photo, list) and photo:
        size = getattr(photo[-1], "file_size", None)
        if size is not None:
            return int(size)
    return None


def _needs_file(message: Any) -> bool:
    return getattr(message, "document", None) is not None or getattr(message, "photo", None) is not None


async def download_feed_file(
    reader: Any,
    message: Any,
    settings: Settings,
    now: datetime,
) -> tuple[FeedFile | None, str | None]:
    cap = byte_cap(settings)
    declared = _declared_size(message)
    if declared is not None and declared > cap:
        return None, "file_too_large"
    tmp_dir = Path(settings.media_tmp_path)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dest = str(tmp_dir / f"feed-{uuid4().hex}.tmp")

    def _pull(path: str = dest) -> Any:
        return reader.download_media(message, file_name=path)

    tmp_path = await with_flood_wait(_pull)
    if not tmp_path:
        return None, "download_empty"
    tmp_path_str = str(tmp_path)
    size = await _size(tmp_path_str)
    if size > cap:
        _remove(tmp_path_str)
        return None, "file_too_large"
    digest = await _hash(tmp_path_str)
    ext = safe_ext(guess_ext(tmp_path_str, _mime(message)))
    storage = LocalStorage(settings.media_local_path)
    await storage.save(tmp_path_str, storage_key(digest, ext))
    _remove(tmp_path_str)
    return (
        FeedFile(sha256=digest, ext=ext, size_bytes=size, downloaded_at=now),
        None,
    )


def _mime(message: Any) -> str | None:
    document = getattr(message, "document", None)
    mime = getattr(document, "mime_type", None)
    return mime if isinstance(mime, str) else None


async def _size(path: str) -> int:
    return os.path.getsize(path)


async def _hash(path: str) -> str:
    return sha256_file(path)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        return


async def read_business_day(
    reader: Any,
    chat_id: int,
    day_start: datetime,
) -> tuple[list[Any], bool]:
    found: list[Any] = []
    truncated = False

    async def pull() -> None:
        nonlocal truncated
        found.clear()
        truncated = False
        async for message in reader.get_chat_history(chat_id):
            raw_date = getattr(message, "date", None)
            if not isinstance(raw_date, datetime):
                continue
            moment = _aware(raw_date)
            if moment < day_start:
                return
            if len(found) >= HISTORY_SCAN_CAP:
                truncated = True
                return
            found.append(message)

    await with_flood_wait(pull)
    return found, truncated


async def remember_message(
    reader: Any,
    session: AsyncSession,
    source: Any,
    message: Any,
    now: datetime,
    *,
    deleted: bool = False,
) -> None:
    normalized = normalize_message(message, deleted=deleted, now=now)
    if normalized is None:
        return
    scenario = parse_scenario(source.scenario_json)
    if scenario.feed is None:
        return
    if not deleted and _needs_file(message):
        stored, error = await download_feed_file(reader, message, _settings(), now)
        if stored is not None:
            normalized = FeedMessage(
                message_id=normalized.message_id,
                message_at=normalized.message_at,
                edited_at=normalized.edited_at,
                deleted=False,
                grouped_id=normalized.grouped_id,
                content_type=normalized.content_type,
                text=normalized.text,
                files=(stored,),
                file_error=None,
            )
        elif error is not None:
            normalized = FeedMessage(
                message_id=normalized.message_id,
                message_at=normalized.message_at,
                edited_at=normalized.edited_at,
                deleted=False,
                grouped_id=normalized.grouped_id,
                content_type=normalized.content_type,
                text=normalized.text,
                file_error=error,
            )
    day = business_date_of(normalized.message_at, scenario.feed.business_tz)
    try:
        run = await ensure_feed_run(session, source, day, now)
    except IntegrityError:
        return
    chat = getattr(message, "chat", None)
    chat_id = int(getattr(chat, "id", source.bot_peer_id))
    await append_feed_event(
        session,
        run=run,
        chat_id=chat_id,
        message=normalized,
        now=now,
    )


def _settings() -> Settings:
    return get_settings()


async def resolve_pending(reader: Any, session: AsyncSession, now: datetime) -> None:
    for source in await load_pending_resolves(session):
        target = source.bot_username or source.bot_peer_id
        if target is None:
            source.peer_resolve_state = "failed"
            source.peer_resolve_error = "peer_missing"
            continue
        chat_ref: int | str = target

        def _fetch(chat_id: int | str = chat_ref) -> Any:
            return reader.get_chat(chat_id)

        try:
            chat = await with_flood_wait(_fetch)
        except AssertionError:
            raise
        except Exception as exc:
            source.peer_resolve_state = "failed"
            source.peer_resolve_error = type(exc).__name__
            await record_source_error(session, source, type(exc).__name__, now)
            continue
        kind = peer_kind(chat)
        if kind not in {"bot", "user"}:
            source.peer_resolve_state = "failed"
            source.peer_resolve_error = "peer_not_bot"
            continue
        source.bot_peer_id = int(chat.id)
        username = getattr(chat, "username", None)
        if isinstance(username, str) and username:
            source.bot_username = username.lstrip("@")
        title = getattr(chat, "title", None) or getattr(chat, "first_name", None)
        if isinstance(title, str) and title:
            source.bot_title = title[:128]
        source.peer_kind = kind
        source.peer_resolve_state = "resolved"
        source.peer_resolve_error = None


async def backfill_source(
    reader: Any,
    session: AsyncSession,
    source: Any,
    now: datetime,
) -> None:
    scenario = parse_scenario(source.scenario_json)
    if scenario.feed is None or source.bot_peer_id is None:
        return
    today = business_date_of(now, scenario.feed.business_tz)
    active = await active_run_for_source(session, source.id)
    if active is not None and active.business_date != today:
        return
    run = await ensure_feed_run(session, source, today, now)
    if run.step_key in {"history_loaded", "history_cap"} or run.business_date is None:
        return
    start, _end = business_day_bounds(run.business_date, scenario.feed.business_tz)
    messages, truncated = await read_business_day(reader, int(source.bot_peer_id), start)
    for message in messages:
        await remember_message(reader, session, source, message, now)
    run.step_key = "history_cap" if truncated else "history_loaded"


async def collect_once(
    reader: Any,
    session: AsyncSession,
    settings: Settings,
    now: datetime,
) -> NoSend:
    guarded = reader if isinstance(reader, NoSend) else NoSend(reader)
    await resolve_pending(guarded, session, now)
    for source in await load_collectible_sources(session):
        await backfill_source(guarded, session, source, now)
    run = await claim_feed_run(
        session,
        now=now,
        lease_seconds=settings.supplier_bot_lease_seconds,
        feed_enabled=settings.supplier_bot_feed_enabled,
    )
    if run is None or run.business_date is None:
        await touch_feed_state(
            session,
            instance_id=os.environ.get("HOSTNAME", "tg-runtime"),
            feed_state="ok",
        )
        return guarded
    owned = await session.get(SupplierBotSource, run.source_id)
    if owned is None:
        return guarded
    scenario = parse_scenario(owned.scenario_json)
    if scenario.feed is None:
        return guarded
    assembly = await assembly_for_source(
        session,
        owned,
        run,
        collected_at=now,
        history_truncated=run.step_key == "history_cap",
        deadline_reached=now >= run.deadline,
    )
    force = bool(
        owned.snapshot_force and owned.snapshot_request_date == run.business_date
    )
    quiet = False
    if assembly.last_part_at is not None:
        last = assembly.last_part_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        quiet = now - last >= timedelta(seconds=scenario.feed.quiet_period_seconds)
    if (
        assembly.status == "ok"
        and assembly.envelope is not None
        and (quiet or now >= run.deadline or force)
    ):
        await publish_feed_snapshot(
            session,
            run_id=run.id,
            expected_fence=run.fence,
            snapshot_json=assembly.envelope,
            file_refs=list(assembly.envelope.get("file_refs") or []),
        )
        if run.baseline_message_id is None:
            run.baseline_message_id = assembly.baseline_message_id
        owned.snapshot_force = False
        owned.snapshot_request_date = None
    elif now >= run.deadline or run.step_key == "history_cap":
        await close_feed_run(session, run, assembly, now)
        owned.snapshot_force = False
        owned.snapshot_request_date = None
    else:
        if run.baseline_message_id is None and assembly.baseline_message_id is not None:
            run.baseline_message_id = assembly.baseline_message_id
        if force:
            owned.snapshot_force = False
        run.lease_until = None
        run.next_attempt_at = now
    await touch_feed_state(
        session,
        instance_id=os.environ.get("HOSTNAME", "tg-runtime"),
        feed_state="ok",
    )
    return guarded
