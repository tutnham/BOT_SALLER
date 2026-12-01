"""Конверт supplier_bot_feed.v1. Копия контракта парсера, без импорта его пакета."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SCHEMA_V1: Literal["supplier_bot_feed.v1"] = "supplier_bot_feed.v1"
ContentType = Literal["text", "document", "photo", "media_group"]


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
    telegram_edited_at: datetime | None = None
    text: str | None = None
    file: EnvelopeFile | None = None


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
        default=SCHEMA_V1,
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
    file_refs: list[EnvelopeFile] = Field(default_factory=list)
    completeness: Completeness
    freshness: Freshness
    collected_at: datetime
    supplier_valid_from: datetime | None = None
    supplier_valid_until: datetime | None = None


def parse_envelope(payload: object) -> tuple[SnapshotEnvelope | None, str | None]:
    """Вернуть конверт или код ошибки. Неизвестный schema не становится ценой."""
    if not isinstance(payload, dict):
        return None, "schema_invalid"
    schema = payload.get("schema")
    if schema != SCHEMA_V1:
        return None, "schema_unsupported" if schema else "schema_invalid"
    try:
        return SnapshotEnvelope.model_validate(payload), None
    except ValidationError:
        return None, "schema_invalid"
