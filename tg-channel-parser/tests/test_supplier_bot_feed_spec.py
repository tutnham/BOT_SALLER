"""FeedSpec validation for broadcast_feed scenarios."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.supplier_bot.scenario import parse_scenario, scenario_hash


def _feed(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "business_tz": "Europe/Moscow",
        "expected_daily_time": "10:00",
        "window_minutes": 90,
        "min_parts": 2,
        "max_parts": 4,
        "max_age_hours": 20,
        "allowed_content_types": ["text", "document"],
    }
    raw.update(overrides)
    return raw


def _broadcast(**feed_overrides: object) -> dict[str, object]:
    return {
        "version": "v3",
        "purpose": "broadcast_feed",
        "actions": [],
        "feed": _feed(**feed_overrides),
    }


def test_broadcast_feed_allows_empty_actions() -> None:
    scenario = parse_scenario(_broadcast())
    assert scenario.actions == []
    assert scenario.feed is not None
    assert scenario.feed.quiet_period_seconds == 30
    assert scenario.feed.require_complete is True
    again = parse_scenario(_broadcast())
    assert scenario_hash(scenario) == scenario_hash(again)


def test_request_price_rejects_empty_actions_and_feed() -> None:
    with pytest.raises(ValidationError):
        parse_scenario({"version": "v1", "purpose": "request_price", "actions": []})
    with pytest.raises(ValidationError):
        parse_scenario(
            {
                "version": "v1",
                "actions": [{"type": "send_text", "key": "request", "text": "/price"}],
                "feed": _feed(),
            }
        )


def test_broadcast_feed_rejects_actions() -> None:
    raw = _broadcast()
    raw["actions"] = [{"type": "send_text", "key": "request", "text": "/price"}]
    with pytest.raises(ValidationError):
        parse_scenario(raw)


@pytest.mark.parametrize(
    "feed",
    [
        _feed(business_tz="Not/AZone"),
        _feed(expected_daily_time="25:00"),
        _feed(quiet_period_seconds=1),
        _feed(quiet_period_seconds=301),
        _feed(max_parts=1, min_parts=2),
        {**_feed(), "extra": True},
    ],
)
def test_feed_spec_rejects_out_of_range(feed: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        parse_scenario(
            {
                "version": "v3",
                "purpose": "broadcast_feed",
                "actions": [],
                "feed": feed,
            }
        )


def test_feed_settings_are_not_secrets() -> None:
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@localhost/x",
        api_auth_token="test-token",
        telegram_api_hash="hash-value",
        telegram_session_string="session-value",
    )
    secrets = settings.secret_values()
    assert settings.supplier_bot_feed_snapshot_time not in secrets
    assert settings.supplier_bot_feed_enabled is False
    assert "hash-value" in secrets
    assert "session-value" in secrets
    assert "test-token" in secrets
