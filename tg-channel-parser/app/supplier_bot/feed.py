"""Deterministic broadcast-feed snapshot. No database and no Telegram I/O."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from app.supplier_bot.scenario import ContentType, FeedSpec

HISTORY_SCAN_CAP = 500
FeedStatus = Literal["ok", "incomplete", "stale", "ambiguous", "paused"]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _canonical(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def event_revision_key(
    *,
    message_id: int,
    message_at: datetime,
    edited_at: datetime | None,
    deleted: bool,
) -> str:
    return hashlib.sha256(
        _canonical(
            {
                "deleted": deleted,
                "edited_at": _iso(edited_at),
                "message_at": _iso(message_at),
                "message_id": message_id,
            }
        )
    ).hexdigest()


def business_day_bounds(business_date: date, tz_name: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    start = datetime.combine(business_date, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def feed_deadline(feed: FeedSpec, business_date: date) -> datetime:
    tz = ZoneInfo(feed.business_tz)
    hour_text, minute_text = feed.expected_daily_time.split(":")
    start = datetime.combine(
        business_date,
        time(int(hour_text), int(minute_text)),
        tzinfo=tz,
    )
    return start + timedelta(minutes=feed.window_minutes, seconds=feed.quiet_period_seconds)


def business_date_of(moment: datetime, tz_name: str) -> date:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(ZoneInfo(tz_name)).date()


@dataclass(frozen=True)
class FeedFile:
    sha256: str
    ext: str
    size_bytes: int
    downloaded_at: datetime


@dataclass(frozen=True)
class FeedMessage:
    message_id: int
    message_at: datetime
    edited_at: datetime | None
    deleted: bool
    grouped_id: int | None
    content_type: str
    text: str | None
    files: tuple[FeedFile, ...] = ()
    file_error: str | None = None


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EnvelopeFile(_Model):
    file_id: str
    sha256: str
    ext: str
    size_bytes: int
    message_id: int
    downloaded_at: datetime


class EnvelopePart(_Model):
    index: int
    message_id: int
    content_type: ContentType
    telegram_message_at: datetime
    telegram_edited_at: datetime | None
    text: str | None
    file: EnvelopeFile | None


class Completeness(_Model):
    parts_seen: int
    min_parts: int
    end_marker_seen: bool
    complete: bool


class Freshness(_Model):
    max_age_hours: int
    oldest_part_at: datetime | None
    within_business_day: bool


class SnapshotEnvelope(_Model):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_name: Literal["supplier_bot_feed.v1"] = Field(
        default="supplier_bot_feed.v1",
        alias="schema",
    )
    source_key: str
    backend_supplier_id: int
    business_date: date
    business_tz: str
    source_revision: str
    scenario_version: str
    scenario_hash: str
    parts: list[EnvelopePart]
    file_refs: list[EnvelopeFile]
    completeness: Completeness
    freshness: Freshness
    collected_at: datetime


@dataclass(frozen=True)
class FeedAssembly:
    status: FeedStatus
    parts_seen: int
    min_parts: int
    end_marker_seen: bool
    source_revision: str | None
    envelope: dict[str, Any] | None
    oldest_part_at: datetime | None
    last_part_at: datetime | None
    baseline_message_id: int | None


def _rank(message: FeedMessage) -> tuple[datetime, int]:
    moment = message.edited_at or message.message_at
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment, 1 if message.deleted else 0


def latest_messages(events: list[FeedMessage]) -> list[FeedMessage]:
    chosen: dict[int, FeedMessage] = {}
    for event in events:
        current = chosen.get(event.message_id)
        if current is None or _rank(event) >= _rank(current):
            chosen[event.message_id] = event
    return [item for item in chosen.values() if not item.deleted]


def _ignored(text: str | None, patterns: list[str]) -> bool:
    if text is None:
        return False
    folded = text.casefold()
    return any(pattern.casefold() in folded for pattern in patterns)


def _in_business_day(moment: datetime, start: datetime, end: datetime) -> bool:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return start <= moment.astimezone(start.tzinfo) < end


def _fresh(moment: datetime, collected_at: datetime, max_age_hours: int) -> bool:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if collected_at.tzinfo is None:
        collected_at = collected_at.replace(tzinfo=UTC)
    return collected_at - moment <= timedelta(hours=max_age_hours)


def _file_payload(message_id: int, stored: FeedFile) -> EnvelopeFile:
    return EnvelopeFile(
        file_id=stored.sha256,
        sha256=stored.sha256,
        ext=stored.ext,
        size_bytes=stored.size_bytes,
        message_id=message_id,
        downloaded_at=stored.downloaded_at,
    )


@dataclass(frozen=True)
class _Part:
    message_id: int
    message_at: datetime
    edited_at: datetime | None
    content_type: str
    text: str | None
    files: tuple[tuple[int, FeedFile], ...]
    file_error: str | None


def _build_parts(messages: list[FeedMessage]) -> list[_Part]:
    singles: list[FeedMessage] = []
    albums: dict[int, list[FeedMessage]] = {}
    for message in messages:
        if message.grouped_id is None:
            singles.append(message)
        else:
            albums.setdefault(message.grouped_id, []).append(message)
    parts: list[_Part] = []
    for message in singles:
        parts.append(
            _Part(
                message_id=message.message_id,
                message_at=message.message_at,
                edited_at=message.edited_at,
                content_type=message.content_type,
                text=message.text,
                files=tuple((message.message_id, item) for item in message.files),
                file_error=message.file_error,
            )
        )
    for group in albums.values():
        ordered = sorted(group, key=lambda item: item.message_id)
        texts = [item.text for item in ordered if item.text]
        edited = [item.edited_at for item in ordered if item.edited_at is not None]
        files = tuple(
            (item.message_id, stored)
            for item in ordered
            for stored in item.files
        )
        errors = [item.file_error for item in ordered if item.file_error]
        parts.append(
            _Part(
                message_id=ordered[0].message_id,
                message_at=ordered[0].message_at,
                edited_at=max(edited) if edited else None,
                content_type="media_group",
                text="\n".join(texts) if texts else None,
                files=files,
                file_error=errors[0] if errors else None,
            )
        )
    parts.sort(key=lambda item: item.message_id)
    return parts


def _source_revision(
    *,
    source_key: str,
    business_date: date,
    parts: list[_Part],
) -> str:
    payload = {
        "source_key": source_key,
        "business_date": business_date.isoformat(),
        "parts": [
            {
                "message_id": part.message_id,
                "message_at": _iso(part.message_at),
                "edited_at": _iso(part.edited_at),
                "part_index": index,
            }
            for index, part in enumerate(parts, start=1)
        ],
        "texts": [part.text or "" for part in parts],
        "file_hashes": [stored.sha256 for part in parts for _, stored in part.files],
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()


def assemble_feed(
    *,
    source_key: str,
    backend_supplier_id: int,
    scenario_version: str,
    scenario_hash: str,
    feed: FeedSpec,
    business_date: date,
    events: list[FeedMessage],
    collected_at: datetime,
    history_truncated: bool = False,
    deadline_reached: bool = False,
) -> FeedAssembly:
    start, end = business_day_bounds(business_date, feed.business_tz)
    allowed = set(feed.allowed_content_types)
    selected: list[FeedMessage] = []
    for message in latest_messages(events):
        content_type = "media_group" if message.grouped_id is not None else message.content_type
        if content_type not in allowed:
            continue
        if not _in_business_day(message.message_at, start, end):
            continue
        if not _fresh(message.message_at, collected_at, feed.max_age_hours):
            continue
        if _ignored(message.text, feed.ignore_patterns):
            continue
        selected.append(
            FeedMessage(
                message_id=message.message_id,
                message_at=message.message_at,
                edited_at=message.edited_at,
                deleted=False,
                grouped_id=message.grouped_id,
                content_type=content_type,
                text=message.text,
                files=message.files,
                file_error=message.file_error,
            )
        )
    parts = _build_parts(selected)
    if feed.start_marker:
        marker = feed.start_marker.casefold()
        start_at = next(
            (
                index
                for index, part in enumerate(parts)
                if part.text and marker in part.text.casefold()
            ),
            None,
        )
        parts = [] if start_at is None else parts[start_at:]
    end_marker_seen = feed.end_marker is None or bool(
        parts and parts[-1].text and feed.end_marker.casefold() in parts[-1].text.casefold()
    )
    file_problem = any(part.file_error for part in parts)
    too_many = len(parts) > feed.max_parts
    ambiguous = history_truncated or too_many or file_problem
    complete = (
        not ambiguous
        and bool(parts)
        and (
            not feed.require_complete
            or (len(parts) >= feed.min_parts and end_marker_seen)
        )
    )
    if ambiguous:
        status: FeedStatus = "ambiguous"
    elif not parts and deadline_reached:
        status = "stale"
    elif complete:
        status = "ok"
    else:
        status = "incomplete"
    revision = _source_revision(
        source_key=source_key,
        business_date=business_date,
        parts=parts,
    ) if parts and not ambiguous else None
    oldest = min((part.message_at for part in parts), default=None)
    last = max(
        (part.edited_at or part.message_at for part in parts),
        default=None,
    )
    envelope: dict[str, Any] | None = None
    if status == "ok" and revision is not None:
        file_refs: list[EnvelopeFile] = []
        envelope_parts: list[EnvelopePart] = []
        for index, part in enumerate(parts, start=1):
            part_files = [
                _file_payload(message_id, stored) for message_id, stored in part.files
            ]
            file_refs.extend(part_files)
            envelope_parts.append(
                EnvelopePart(
                    index=index,
                    message_id=part.message_id,
                    content_type=part.content_type,  # type: ignore[arg-type]
                    telegram_message_at=part.message_at,
                    telegram_edited_at=part.edited_at,
                    text=part.text,
                    file=part_files[0] if len(part_files) == 1 else None,
                )
            )
        built = SnapshotEnvelope(
            source_key=source_key,
            backend_supplier_id=backend_supplier_id,
            business_date=business_date,
            business_tz=feed.business_tz,
            source_revision=revision,
            scenario_version=scenario_version,
            scenario_hash=scenario_hash,
            parts=envelope_parts,
            file_refs=file_refs,
            completeness=Completeness(
                parts_seen=len(parts),
                min_parts=feed.min_parts,
                end_marker_seen=end_marker_seen,
                complete=True,
            ),
            freshness=Freshness(
                max_age_hours=feed.max_age_hours,
                oldest_part_at=oldest,
                within_business_day=True,
            ),
            collected_at=collected_at,
        )
        envelope = built.model_dump(mode="json", by_alias=True)
    return FeedAssembly(
        status=status,
        parts_seen=len(parts),
        min_parts=feed.min_parts,
        end_marker_seen=end_marker_seen,
        source_revision=revision,
        envelope=envelope,
        oldest_part_at=oldest,
        last_part_at=last,
        baseline_message_id=parts[0].message_id if parts else None,
    )


def operator_diagnostics(assembly: FeedAssembly) -> str:
    return json.dumps(
        {
            "end_marker_seen": assembly.end_marker_seen,
            "min_parts": assembly.min_parts,
            "oldest_part_at": _iso(assembly.oldest_part_at),
            "parts_seen": assembly.parts_seen,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
