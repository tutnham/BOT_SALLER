"""Единый приём трёх каналов цен бота поставщика."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Supplier, SupplierBotInbox
from app.services.price_service import insert_raw_price, parse_raw_prices_for_ids
from app.services.supplier_bot_envelope import SnapshotEnvelope, parse_envelope
from app.utils.business_time import get_business_day_bounds

IngestChannel = Literal["feed_snapshot", "business_update", "staff_click"]

_SOURCE_KIND = {
    "feed_snapshot": "supplier_bot_feed",
    "business_update": "supplier_bot_business",
    "staff_click": "supplier_bot_click",
}


@dataclass(frozen=True)
class IngestResult:
    status: str
    inbox_id: int | None = None
    raw_price_id: int | None = None
    error_code: str | None = None
    parsed: bool = False


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _price_moment(envelope: SnapshotEnvelope) -> datetime | None:
    if envelope.supplier_valid_from is not None:
        return _as_utc(envelope.supplier_valid_from)
    moments = [_as_utc(part.telegram_message_at) for part in envelope.parts]
    if not moments:
        return None
    return min(moments)


def _same_business_day(moment: datetime, tz_name: str) -> bool:
    start, end = get_business_day_bounds(datetime.now(UTC), tz_name)
    return start <= moment < end


def _statuses(envelope: SnapshotEnvelope, price_at: datetime | None) -> tuple[str, str]:
    settings = get_settings()
    if price_at is None:
        freshness = "unknown"
    elif not envelope.freshness.within_business_day or not _same_business_day(
        price_at, settings.tz
    ):
        freshness = "stale"
    else:
        freshness = "fresh"
    if envelope.completeness.complete and freshness == "fresh":
        completeness = "complete"
    elif envelope.completeness.complete:
        completeness = "complete"
    else:
        completeness = "incomplete"
    return completeness, freshness


def _joined_text(envelope: SnapshotEnvelope) -> str:
    chunks = [part.text.strip() for part in envelope.parts if part.text and part.text.strip()]
    return "\n".join(chunks)


async def ingest_bot_price(
    session: AsyncSession,
    *,
    source_key: str,
    ingest_channel: IngestChannel,
    payload: dict[str, Any],
    collect_request_id: Any = None,
) -> IngestResult:
    """Сохранить снимок. Повтор того же revision ничего не пишет второй раз."""
    if not get_settings().supplier_bot_ingest_enabled:
        return IngestResult(status="skipped", error_code="ingest_disabled")

    envelope, error_code = parse_envelope(payload)
    if envelope is None or error_code is not None:
        stored = await _store_rejected(
            session,
            source_key=source_key,
            ingest_channel=ingest_channel,
            payload=payload,
            error_code=error_code or "schema_invalid",
            collect_request_id=collect_request_id,
        )
        return stored

    if envelope.source_key != source_key:
        return await _store_rejected(
            session,
            source_key=source_key,
            ingest_channel=ingest_channel,
            payload=payload,
            error_code="source_key_mismatch",
            collect_request_id=collect_request_id,
            revision=envelope.source_revision,
            business_date=envelope.business_date,
        )

    existing = await session.scalar(
        select(SupplierBotInbox).where(
            SupplierBotInbox.source_key == source_key,
            SupplierBotInbox.source_revision == envelope.source_revision,
        )
    )
    if existing is not None:
        return IngestResult(
            status="duplicate",
            inbox_id=existing.id,
            raw_price_id=existing.raw_price_id,
        )

    supplier = await session.get(Supplier, envelope.backend_supplier_id)
    if supplier is None or supplier.bot_source_key != source_key:
        rejected = await _store_rejected(
            session,
            source_key=source_key,
            ingest_channel=ingest_channel,
            payload=payload,
            error_code="supplier_mismatch",
            collect_request_id=collect_request_id,
            revision=envelope.source_revision,
            business_date=envelope.business_date,
            supplier_id=envelope.backend_supplier_id,
        )
        return rejected

    price_at = _price_moment(envelope)
    completeness, freshness = _statuses(envelope, price_at)
    text = _joined_text(envelope)
    eligible = completeness == "complete" and freshness == "fresh" and bool(text)
    raw_id: int | None = None
    parsed = False
    if text:
        message_ids = [part.message_id for part in envelope.parts]
        edited = [
            _as_utc(part.telegram_edited_at)
            for part in envelope.parts
            if part.telegram_edited_at is not None
        ]
        raw, _is_new = await insert_raw_price(
            session,
            supplier_id=supplier.id,
            text=text,
            source=_SOURCE_KIND[ingest_channel],
            source_post_id=min(message_ids) if message_ids else None,
            post_date=price_at,
            source_kind=_SOURCE_KIND[ingest_channel],
            source_key=source_key,
            source_revision=envelope.source_revision,
            collect_request_id=collect_request_id,
            telegram_message_at=price_at,
            telegram_edited_at=max(edited) if edited else None,
            fetched_at=_as_utc(envelope.collected_at),
            supplier_valid_from=(
                _as_utc(envelope.supplier_valid_from)
                if envelope.supplier_valid_from is not None
                else None
            ),
            supplier_valid_until=(
                _as_utc(envelope.supplier_valid_until)
                if envelope.supplier_valid_until is not None
                else None
            ),
            freshness_status=freshness,
        )
        if raw is not None:
            raw_id = raw.id
            # Категория в боте поставщика идёт в тот же разбор, что посты каналов:
            # parse_raw_prices_for_ids вызывает llm.parse_price_list (DeepSeek).
            if eligible or ingest_channel == "business_update":
                stats = await parse_raw_prices_for_ids(session, [raw.id])
                inserted = getattr(stats, "inserted", None)
                parsed = (inserted if isinstance(inserted, int) else int(stats or 0)) > 0
    moments = [_as_utc(part.telegram_message_at) for part in envelope.parts]
    inbox = SupplierBotInbox(
        source_key=source_key,
        backend_supplier_id=supplier.id,
        business_date=envelope.business_date,
        ingest_channel=ingest_channel,
        source_revision=envelope.source_revision,
        payload_json=payload,
        parts_count=len(envelope.parts),
        completeness_status=completeness,
        freshness_status=freshness,
        telegram_first_at=min(moments) if moments else price_at,
        telegram_last_at=max(moments) if moments else price_at,
        collected_at=_as_utc(envelope.collected_at),
        collect_request_id=collect_request_id,
        raw_price_id=raw_id,
    )
    session.add(inbox)
    if ingest_channel == "feed_snapshot":
        supplier.bot_last_sync_at = datetime.now(UTC)
    elif ingest_channel == "staff_click":
        supplier.bot_last_collect_at = datetime.now(UTC)
    await session.flush()
    if raw_id is not None:
        from app.db.models import RawPrice

        raw_row = await session.get(RawPrice, raw_id)
        if raw_row is not None and raw_row.inbox_id is None:
            raw_row.inbox_id = inbox.id
            await session.flush()
    return IngestResult(
        status="stored",
        inbox_id=inbox.id,
        raw_price_id=raw_id,
        parsed=parsed,
    )


async def _store_rejected(
    session: AsyncSession,
    *,
    source_key: str,
    ingest_channel: IngestChannel,
    payload: dict[str, Any],
    error_code: str,
    collect_request_id: Any,
    revision: str | None = None,
    business_date: Any = None,
    supplier_id: int | None = None,
) -> IngestResult:
    from app.services.daily_sku_price_service import business_date_only

    source_revision = revision or _fallback_revision(payload, error_code)
    existing = await session.scalar(
        select(SupplierBotInbox).where(
            SupplierBotInbox.source_key == source_key,
            SupplierBotInbox.source_revision == source_revision,
        )
    )
    if existing is not None:
        return IngestResult(
            status="duplicate",
            inbox_id=existing.id,
            error_code=existing.error_code,
        )
    day = business_date or business_date_only()
    inbox = SupplierBotInbox(
        source_key=source_key,
        backend_supplier_id=supplier_id,
        business_date=day,
        ingest_channel=ingest_channel,
        source_revision=source_revision,
        payload_json=payload if isinstance(payload, dict) else {"raw": str(payload)},
        parts_count=0,
        completeness_status="incomplete",
        freshness_status="unknown",
        collect_request_id=collect_request_id,
        error_code=error_code,
    )
    session.add(inbox)
    await session.flush()
    return IngestResult(status="rejected", inbox_id=inbox.id, error_code=error_code)


def _fallback_revision(payload: object, error_code: str) -> str:
    if isinstance(payload, dict):
        revision = payload.get("source_revision")
        if isinstance(revision, str) and revision:
            return revision
    return f"invalid:{error_code}"
