"""Supplier-bot scenarios are strict allowlists, not free-form actions."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.supplier_bot.scenario import parse_scenario, scenario_hash


def _raw() -> dict[str, object]:
    return {
        "version": "v1",
        "actions": [{"type": "send_text", "key": "request", "text": "/price"}],
    }


def test_scenario_hash_is_canonical() -> None:
    first = parse_scenario(_raw())
    reordered = {
        "response": {
            "allowed_content_types": ["text", "document"],
            "timeout_seconds": 90,
            "quiet_period_seconds": 10,
            "expected_messages": None,
        },
        "actions": [{"text": "/price", "key": "request", "type": "send_text"}],
        "purpose": "request_price",
        "version": "v1",
        "freshness_mode": "new_response",
        "observation_window_seconds": 0,
    }
    second = parse_scenario(reordered)
    assert scenario_hash(first) == scenario_hash(second)


@pytest.mark.parametrize(
    "action",
    [
        {"type": "send_text", "key": "request", "text": "Оплатить заказ"},
        {"type": "send_text", "key": "request", "text": "https://example.com/price"},
        {"type": "send_text", "key": "request", "text": "/price\n/start"},
        {"type": "click_callback", "key": "request", "callback_data": "confirm_order"},
        {"type": "click_callback", "key": "request", "callback_data": "x" * 65},
        {"type": "send_text", "key": "request", "text": "/price\u2028x"},
        {"type": "send_text", "key": "request", "text": "/price\u200b"},
        {"type": "send_text", "key": "request", "text": "t.me/bot"},
        {"type": "send_text", "key": "request", "text": "www.example"},
        {"type": "send_text", "key": "request", "text": "\u043erder"},
        {"type": "send_text", "key": "request", "text": "купить"},
        {"type": "send_text", "key": "request", "text": "checkout now"},
        {"type": "send_text", "key": "request", "text": "price прайс"},
    ],
)
def test_scenario_rejects_unsafe_or_invalid_actions(action: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        parse_scenario({"version": "v1", "actions": [action]})


def test_scenario_rejects_unknown_fields_and_duplicate_keys() -> None:
    raw = _raw()
    raw["actions"] = [
        {"type": "send_text", "key": "request", "text": "/price"},
        {"type": "send_text", "key": "request", "text": "Прайс"},
    ]
    with pytest.raises(ValidationError):
        parse_scenario(raw)
    with pytest.raises(ValidationError):
        parse_scenario({**_raw(), "auto_order": True})


@pytest.mark.parametrize("text", ["/price", "Прайс", "display", "border"])
def test_scenario_allows_price_commands(text: str) -> None:
    scenario = parse_scenario(
        {"version": "v1", "actions": [{"type": "send_text", "key": "request", "text": text}]}
    )
    assert scenario.actions[0].text == text


def test_callback_accepts_64_ascii_bytes() -> None:
    data = "a" * 64
    scenario = parse_scenario(
        {
            "version": "v1",
            "actions": [
                {"type": "click_callback", "key": "request", "callback_data": data}
            ],
        }
    )
    action = scenario.actions[0]
    assert action.callback_data == data
