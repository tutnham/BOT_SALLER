"""Strict allowlist scenarios for supplier-bot pilot."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class SupplierBotScenario(ScenarioModel):
    version: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    purpose: Literal["request_price"] = "request_price"
    actions: list[BotAction] = Field(min_length=1, max_length=32)
    response: ResponseSpec = Field(default_factory=ResponseSpec)
    freshness_mode: Literal["new_response", "supplier_validity"] = "new_response"
    observation_window_seconds: int = Field(default=0, ge=0, le=3600)

    @model_validator(mode="after")
    def validate_scenario(self) -> SupplierBotScenario:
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
    return json.dumps(
        scenario.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def scenario_hash(scenario: SupplierBotScenario) -> str:
    return hashlib.sha256(canonical_scenario_bytes(scenario)).hexdigest()


def parse_scenario(raw: dict[str, object]) -> SupplierBotScenario:
    return SupplierBotScenario.model_validate(raw)
