"""Snapshot assembly, revision, age, albums, and the no-send guard."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.supplier_bot.feed import FeedFile, FeedMessage, assemble_feed
from app.supplier_bot.feed_collect import NoSend, is_forbidden_call, read_business_day
from app.supplier_bot.scenario import parse_scenario


def _scenario() -> object:
    return parse_scenario(
        {
            "version": "v3",
            "purpose": "broadcast_feed",
            "actions": [],
            "feed": {
                "business_tz": "Europe/Moscow",
                "expected_daily_time": "09:00",
                "window_minutes": 120,
                "quiet_period_seconds": 30,
                "min_parts": 2,
                "max_parts": 3,
                "end_marker": "конец",
                "allowed_content_types": ["text", "document", "photo", "media_group"],
                "require_complete": True,
                "max_age_hours": 20,
                "ignore_patterns": ["меню"],
            },
        }
    )


def _message(
    message_id: int,
    text: str,
    *,
    at: datetime,
    edited_at: datetime | None = None,
    grouped_id: int | None = None,
    content_type: str = "text",
    files: tuple[FeedFile, ...] = (),
) -> FeedMessage:
    return FeedMessage(
        message_id=message_id,
        message_at=at,
        edited_at=edited_at,
        deleted=False,
        grouped_id=grouped_id,
        content_type=content_type,
        text=text,
        files=files,
    )


def _assemble(events: list[FeedMessage], **overrides: object) -> object:
    scenario = _scenario()
    assert scenario.feed is not None
    values: dict[str, object] = {
        "source_key": "supplier_one",
        "backend_supplier_id": 7,
        "scenario_version": scenario.version,
        "scenario_hash": "abc",
        "feed": scenario.feed,
        "business_date": date(2026, 12, 1),
        "events": events,
        "collected_at": datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        "deadline_reached": True,
    }
    values.update(overrides)
    return assemble_feed(**values)  # type: ignore[arg-type]


def test_revision_is_stable_until_edit() -> None:
    at = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    events = [
        _message(1, "часть 1", at=at),
        _message(2, "конец прайса", at=at + timedelta(minutes=5)),
    ]
    first = _assemble(events)
    second = _assemble(events)
    assert first.status == "ok"
    assert first.envelope is not None
    assert first.source_revision == second.source_revision
    assert first.envelope["schema"] == "supplier_bot_feed.v1"
    assert "price" not in first.envelope
    edited = [
        events[0],
        _message(
            2,
            "конец прайса",
            at=at + timedelta(minutes=5),
            edited_at=at + timedelta(minutes=20),
        ),
    ]
    changed = _assemble(edited)
    assert changed.source_revision != first.source_revision


def test_incomplete_without_end_marker_or_min_parts() -> None:
    at = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    short = _assemble([_message(1, "только одна", at=at)])
    assert short.envelope is None
    assert short.status == "incomplete"
    no_marker = _assemble(
        [
            _message(1, "часть 1", at=at),
            _message(2, "часть 2", at=at),
        ]
    )
    assert no_marker.envelope is None
    assert no_marker.status == "incomplete"


def test_ignore_pattern_and_too_many_parts() -> None:
    at = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    menu = _assemble(
        [
            _message(1, "Главное меню", at=at),
            _message(2, "конец", at=at),
        ]
    )
    assert menu.envelope is None
    many = _assemble(
        [
            _message(1, "a", at=at),
            _message(2, "b", at=at),
            _message(3, "c", at=at),
            _message(4, "конец", at=at),
        ]
    )
    assert many.status == "ambiguous"
    assert many.envelope is None


def test_old_message_fetched_today_is_refused() -> None:
    yesterday = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
    refused = _assemble(
        [
            _message(1, "часть 1", at=yesterday),
            _message(2, "конец", at=yesterday),
        ]
    )
    assert refused.envelope is None
    assert refused.status == "stale"


def test_message_inside_business_day_is_accepted() -> None:
    at = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)
    accepted = _assemble(
        [
            _message(1, "часть 1", at=at),
            _message(2, "конец прайса", at=at + timedelta(minutes=1)),
        ],
        deadline_reached=False,
    )
    assert accepted.status == "ok"
    assert accepted.envelope["freshness"]["within_business_day"] is True


def test_media_group_is_one_part_in_message_order() -> None:
    at = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    assembly = _assemble(
        [
            _message(3, "c", at=at, grouped_id=9),
            _message(1, "a", at=at, grouped_id=9),
            _message(2, "b", at=at, grouped_id=9),
            _message(4, "конец", at=at + timedelta(minutes=1)),
        ]
    )
    assert assembly.status == "ok"
    assert assembly.parts_seen == 2
    assert assembly.envelope["parts"][0]["text"] == "a\nb\nc"
    assert assembly.envelope["parts"][0]["content_type"] == "media_group"
    assert assembly.envelope["parts"][0]["message_id"] == 1


def test_deleted_revision_drops_the_part() -> None:
    at = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    deleted = FeedMessage(
        message_id=2,
        message_at=at,
        edited_at=at + timedelta(minutes=10),
        deleted=True,
        grouped_id=None,
        content_type="text",
        text=None,
    )
    assembly = _assemble(
        [
            _message(1, "часть 1", at=at),
            _message(2, "конец", at=at),
            deleted,
        ]
    )
    assert assembly.envelope is None


@pytest.mark.asyncio
async def test_history_read_does_not_send() -> None:
    class Inner:
        def get_chat_history(self, chat_id: int) -> object:
            async def _gen() -> object:
                yield SimpleNamespace(
                    id=11,
                    date=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
                    text="прайс",
                    outgoing=False,
                    chat=SimpleNamespace(id=chat_id),
                )

            return _gen()

        def send_message(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("send_message")

    guard = NoSend(Inner())
    start = datetime(2026, 12, 1, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))
    messages, truncated = await read_business_day(guard, 5, start)
    assert truncated is False
    assert len(messages) == 1
    assert guard.forbidden_calls == 0
    with pytest.raises(AssertionError, match="send_message"):
        guard.send_message()
    assert guard.forbidden_calls == 1
    assert is_forbidden_call("request_callback_answer")
    assert is_forbidden_call("click_callback")
    assert is_forbidden_call("read_chat_history")
