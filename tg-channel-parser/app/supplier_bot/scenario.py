"""Strict allowlist scenarios for supplier-bot pilot."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_CONTENT_TYPES = {"text", "document", "photo", "media_group"}
_FORBIDDEN_ACTION_WORDS = (
    "оплат",
    "заказ",
    "резерв",
    "подтвер",
    "удал",
    "настрой",
    "купить",
    "бронь",
    "отмен",
    "pay",
    "order",
    "reserve",
    "confirm",
    "delete",
    "settings",
    "buy",
    "checkout",
)
_LETTERS = "A-Za-zА-Яа-яЁё"
_FORBIDDEN_PATTERN = re.compile(
    "(?<!["
    + _LETTERS
    + "])(?:"
    + "|".join(re.escape(word) for word in _FORBIDDEN_ACTION_WORDS)
    + ")"
)
_SEND_TEXT = re.compile(r"^/?[0-9A-Za-zА-Яа-яЁё _-]{1,64}$")


class ScenarioModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _forbidden_char(char: str) -> bool:
    category = unicodedata.category(char)
    return category.startswith("C") or category in {"Zl", "Zp"}


def _normalize_action_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    if any(_forbidden_char(char) for char in normalized):
        raise ValueError("action text contains forbidden characters")
    if not normalized or normalized != normalized.strip():
        raise ValueError("action text must be one non-empty line")
    return normalized


def _reject_forbidden_words(value: str) -> None:
    if _FORBIDDEN_PATTERN.search(value.casefold()):
        raise ValueError("action is outside price-request scope")


def _reject_mixed_scripts(value: str) -> None:
    scripts: set[str] = set()
    for char in value:
        upper = char.upper()
        if "A" <= upper <= "Z":
            scripts.add("latin")
        elif "А" <= char <= "я" or char in "Ёё":
            scripts.add("cyrillic")
    if len(scripts) > 1:
        raise ValueError("action text mixes scripts")


class SendTextAction(ScenarioModel):
    type: Literal["send_text"]
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    text: str = Field(min_length=1, max_length=65)
    expect_response: bool = True

    @model_validator(mode="after")
    def validate_text(self) -> SendTextAction:
        text = _normalize_action_text(self.text)
        _reject_mixed_scripts(text)
        if not _SEND_TEXT.fullmatch(text):
            raise ValueError("action text is outside the allowlist")
        _reject_forbidden_words(text)
        self.text = text
        return self


class ClickCallbackAction(ScenarioModel):
    type: Literal["click_callback"]
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    callback_data: str = Field(min_length=1, max_length=64)
    message_ref: Literal["latest_bot_message"] = "latest_bot_message"
    expect_response: bool = True

    @model_validator(mode="after")
    def validate_callback(self) -> ClickCallbackAction:
        data = _normalize_action_text(self.callback_data)
        if any(ord(char) < 32 or ord(char) > 126 for char in data):
            raise ValueError("callback_data must be printable ASCII")
        if len(data.encode("ascii")) > 64:
            raise ValueError("callback_data exceeds 64 bytes")
        if "://" in data.casefold():
            raise ValueError("callback_data must not contain a URL")
        _reject_forbidden_words(data)
        self.callback_data = data
        return self


BotAction = Annotated[SendTextAction | ClickCallbackAction, Field(discriminator="type")]


ContentType = Literal["text", "document", "photo", "media_group"]


def _default_content_types() -> list[ContentType]:
    return ["text", "document"]


class ResponseSpec(ScenarioModel):
    expected_messages: int | None = Field(default=None, ge=1, le=1000)
    quiet_period_seconds: int = Field(default=10, ge=2, le=120)
    timeout_seconds: int = Field(default=90, ge=5, le=600)
    allowed_content_types: list[ContentType] = Field(
        default_factory=_default_content_types
    )


def _default_feed_content_types() -> list[ContentType]:
    return ["text", "document"]


class FeedSpec(ScenarioModel):
    business_tz: str = Field(min_length=1, max_length=64)
    expected_daily_time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    window_minutes: int = Field(ge=1, le=240)
    quiet_period_seconds: int = Field(default=30, ge=2, le=300)
    min_parts: int = Field(ge=1, le=100)
    max_parts: int = Field(ge=1, le=100)
    end_marker: str | None = Field(default=None, max_length=64)
    start_marker: str | None = Field(default=None, max_length=64)
    allowed_content_types: list[ContentType] = Field(
        min_length=1, default_factory=_default_feed_content_types
    )
    require_complete: bool = True
    max_age_hours: int = Field(ge=1, le=72)
    ignore_patterns: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("business_tz")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:
            raise ValueError("unknown business_tz") from exc
        return value

    @field_validator("end_marker", "start_marker")
    @classmethod
    def trimmed_marker(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value or value != value.strip():
            raise ValueError("marker must be trimmed and non-empty")
        return value

    @field_validator("ignore_patterns")
    @classmethod
    def trimmed_patterns(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item or item != item.strip() or len(item) > 64:
                raise ValueError("ignore pattern must be 1..64 trimmed characters")
        return value

    @field_validator("allowed_content_types")
    @classmethod
    def known_content_types(cls, value: list[ContentType]) -> list[ContentType]:
        if len(value) != len(set(value)):
            raise ValueError("duplicate content type")
        if not set(value).issubset(_CONTENT_TYPES):
            raise ValueError("unsupported content type")
        return value

    @model_validator(mode="after")
    def parts_range(self) -> FeedSpec:
        if self.max_parts < self.min_parts:
            raise ValueError("max_parts is below min_parts")
        return self


class SupplierBotScenario(ScenarioModel):
    version: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    purpose: Literal["request_price", "broadcast_feed"] = "request_price"
    actions: list[BotAction] = Field(default_factory=list, max_length=32)
    response: ResponseSpec = Field(default_factory=ResponseSpec)
    freshness_mode: Literal["new_response", "supplier_validity"] = "new_response"
    observation_window_seconds: int = Field(default=0, ge=0, le=3600)
    feed: FeedSpec | None = None

    @model_validator(mode="after")
    def validate_scenario(self) -> SupplierBotScenario:
        if self.purpose == "broadcast_feed":
            if self.actions:
                raise ValueError("broadcast_feed actions must be empty")
            if self.feed is None:
                raise ValueError("broadcast_feed requires feed")
            return self
        if not 1 <= len(self.actions) <= 32:
            raise ValueError("request_price requires actions")
        if self.feed is not None:
            raise ValueError("request_price cannot include feed")
        keys = [action.key for action in self.actions]
        if len(keys) != len(set(keys)):
            raise ValueError("action keys must be unique")
        if len(self.actions) > 1 and any(
            not action.expect_response for action in self.actions[:-1]
        ):
            raise ValueError("intermediate actions must expect a response")
        if not set(self.response.allowed_content_types).issubset(_CONTENT_TYPES):
            raise ValueError("unsupported response content type")
        return self


def canonical_scenario_bytes(scenario: SupplierBotScenario) -> bytes:
    payload = scenario.model_dump(mode="json")
    if payload.get("feed") is None:
        payload.pop("feed", None)
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def scenario_hash(scenario: SupplierBotScenario) -> str:
    return hashlib.sha256(canonical_scenario_bytes(scenario)).hexdigest()


def parse_scenario(raw: dict[str, object]) -> SupplierBotScenario:
    return SupplierBotScenario.model_validate(raw)
