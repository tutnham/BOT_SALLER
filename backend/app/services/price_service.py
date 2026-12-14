"""Morning price pipeline (TECH DOC §9.5)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

from loguru import logger
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db.models import (
    MarkupRule,
    Owner,
    ParsedItem,
    PriceListDraft,
    RawPrice,
    Supplier,
    TelegramOutbox,
    TelegramOutboxStatus,
)
from app.llm.client import LLMProviderError, get_llm_client
from app.llm.schemas import (
    ParsedPriceItem,
    ParsedPriceList,
    validate_price_list_payload,
)
from app.parsers.cache import get_cached, normalize_input_text, set_cached
from app.parsers.canonical_sku import bridge_parsed_to_canonical, request_covers_price_key
from app.parsers.price_parse import (
    count_price_like_tokens,
    regex_fallback_line_items,
    sim_for_materialized_line,
)
from app.parsers.product_normalizer import (
    canonicalize_catalog_fields,
    extract_product_attrs,
    family_code,
    fields_from_title,
    normalize_variant_label,
    sku_key_fields_strict,
)
from app.services.audit_service import record_audit
from app.services.markup_service import (
    MARKUP_CATEGORIES,
    ensure_markup_rule_for_product,
    get_markup,
    invalidate_markup_rules_cache,
    load_rules,
    markup_category_label,
    markup_rule_label,
    retire_shadowed_custom_rules,
)
from app.services.ops_status_service import llm_configuration_snapshot
from app.services.parser_client import (
    MANUAL_CHANNEL_HISTORY_LIMIT,
    ParserClientError,
    ParserPost,
    classify_parser_error,
    get_latest_posts,
    iter_posts,
    list_channels,
)
from app.services.parser_diagnostics import (
    Reason,
    alert_morning_price,
    alert_reasons,
    diagnose_morning_price,
    diagnose_partial_drop,
    record_price_sanity_counters,
)
from app.services.publish_channel_service import resolve_publish_targets
from app.telegram.client import TelegramClientProtocol, TelegramSendError
from app.telegram.keyboards import CallbackData, button, inline_keyboard, menu_button
from app.templates.messages_ru import render_template
from app.utils.html import TELEGRAM_HTML_PARSE_MODE, sanitize_telegram_html

CHANNEL_PRICE_CONTENT_TYPES = ("text", "photo", "document", "media_group")
RAW_PRICE_PARSE_BATCH = 200


class IngestStats(NamedTuple):
    """Итоги выгрузки из парсера. Поля 0/1 совпадают со старым ``tuple[int, int]``."""

    raw_new: int
    degraded: int
    channels_checked: int = 0
    posts_seen: int = 0
    posts_without_text: int = 0
    faults: tuple[str, ...] = ()


class LatestIngestResult(NamedTuple):
    stats: IngestStats
    raw_price_ids: tuple[int, ...]


class ParseStats(NamedTuple):
    """Итоги разбора сырых постов в parsed_items (в т.ч. резерв без LLM)."""

    inserted: int
    llm_empty_with_tokens: int
    regex_fallback_rows: int

    @property
    def degraded(self) -> bool:
        return self.llm_empty_with_tokens > 0


MANUAL_PRICE_LATEST_POSTS = MANUAL_CHANNEL_HISTORY_LIMIT
_LAST_MESSAGES_JOIN = "\n\n---\n\n"


def combine_latest_post_texts(
    posts: list[ParserPost],
) -> tuple[str, datetime | None, int | None, str | None]:
    """Склеить тексты последних постов канала (от старых к новым) для одного вызова LLM."""
    ordered = sorted(
        posts,
        key=lambda p: (_as_utc(p.post_date), int(p.post_id)),
    )
    blocks: list[str] = []
    newest_date: datetime | None = None
    newest_post_id: int | None = None
    newest_link: str | None = None
    for post in ordered:
        text_body = (post.raw_text or "").strip()
        if not text_body:
            continue
        blocks.append(text_body)
        post_date = _as_utc(post.post_date)
        if newest_date is None or post_date >= newest_date:
            newest_date = post_date
            newest_post_id = int(post.post_id)
            newest_link = post.message_link
    if not blocks:
        return "", None, None, None
    return _LAST_MESSAGES_JOIN.join(blocks), newest_date, newest_post_id, newest_link


def build_raw_price_content_hash(supplier_id: int, raw_text: str) -> str:
    """D1: hash includes supplier_id so identical texts from two suppliers stay distinct."""
    normalized = normalize_input_text(raw_text)
    payload = f"{supplier_id}:{normalized}".encode()
    return hashlib.sha256(payload).hexdigest()


def build_sku_key(item: ParsedPriceItem | dict[str, Any]) -> str:
    if isinstance(item, ParsedPriceItem):
        model = item.model or ""
        storage = item.storage or ""
        color = item.color or ""
        region = item.region or ""
        sim = item.sim or ""
    else:
        model = item.get("model") or ""
        storage = item.get("storage") or ""
        color = item.get("color") or ""
        region = item.get("region") or ""
        sim = item.get("sim") or ""
    return f"{model}|{storage}|{color}|{region}|{sim}"


def _hierarchy_columns(
    item: ParsedPriceItem, *, model: str | None, storage: str | None
) -> dict[str, str | None]:
    text = " ".join(
        part
        for part in (model, storage, item.color, item.region, item.sim)
        if part
    )
    fields = fields_from_title(text)

    def pick(key: str) -> str | None:
        raw = getattr(item, key, None)
        if raw:
            if key == "variant":
                return normalize_variant_label(str(raw)) or None
            if key == "family":
                return family_code(str(raw))
            return str(raw).strip() or None
        return fields[key] or None

    family = pick("family")
    brand = pick("brand")
    if family in {"iphone", "ipad", "macbook", "airpods", "apple_watch"}:
        brand = "Apple"
    return {
        "brand": brand,
        "family": family,
        "generation": pick("generation"),
        "variant": pick("variant"),
    }


def canonical_sku_key(
    *,
    model: str | None,
    storage: str | None,
    color: str | None,
    region: str | None,
    sim: str | None,
    strict: bool = False,
) -> str:
    """sku_key with the canonical product name, same as new parsed_items rows.

    Rows materialized before canonicalization keep raw-model keys; recomputing
    with this helper merges them with post-deploy rows of the same product.
    ``strict`` additionally normalizes the key tail for every brand, so one
    Samsung position from two channels collapses into one sku_key.
    """
    if strict:
        return build_sku_key(
            sku_key_fields_strict(
                model=model, storage=storage, color=color, region=region, sim=sim
            )
        )
    canonical_model, canonical_storage = canonicalize_catalog_fields(model, storage)
    return build_sku_key(
        {
            "model": canonical_model,
            "storage": canonical_storage,
            "color": color,
            "region": region,
            "sim": sim,
        }
    )


def format_sku_title(
    *,
    model: str | None,
    storage: str | None,
    color: str | None,
    region: str | None,
    sim: str | None,
) -> str:
    parts = [p for p in (model, storage, color, region, sim) if p]
    return " ".join(parts).strip() or "—"


def format_rub_amount(amount: Decimal | str | int) -> str:
    """47000.00 -> «47 000 ₽»."""
    value = Decimal(str(amount))
    if value == value.to_integral_value():
        body = f"{int(value):,}".replace(",", " ")
    else:
        body = f"{value.quantize(Decimal('0.01')):,.2f}".replace(",", " ")
    return f"{body} ₽"


def present_parser_title(
    *,
    model: str | None,
    storage: str | None,
    color: str | None,
    region: str | None,
    sim: str | None,
) -> str:
    canonical, parsed_storage = canonicalize_catalog_fields(model, storage)
    return format_sku_title(
        model=canonical or model,
        storage=storage or parsed_storage,
        color=color,
        region=region,
        sim=sim,
    )


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _today_start_utc(tz_name: str) -> datetime:
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    start_local = datetime.combine(now_local.date(), time.min, tzinfo=tz)
    return start_local.astimezone(UTC)


def channel_price_sync_from(supplier: Supplier, tz_name: str) -> datetime:
    """Incremental cursor, or start of today so old history stays out of the draft."""
    if supplier.last_price_sync_at is not None:
        return supplier.last_price_sync_at
    return _today_start_utc(tz_name)


def _item_passes_confidence(item: ParsedPriceItem, threshold: float) -> bool:
    return item.confidence >= threshold


async def insert_raw_price(
    session: AsyncSession,
    *,
    supplier_id: int,
    text: str,
    source: str,
    source_post_id: int | None = None,
    source_message_link: str | None = None,
    post_date: datetime | None = None,
    source_kind: str | None = None,
    source_key: str | None = None,
    source_revision: str | None = None,
    collect_request_id: UUID | None = None,
    telegram_message_at: datetime | None = None,
    telegram_edited_at: datetime | None = None,
    fetched_at: datetime | None = None,
    supplier_valid_from: datetime | None = None,
    supplier_valid_until: datetime | None = None,
    freshness_status: str | None = None,
) -> tuple[RawPrice | None, bool]:
    """
    Conflict-safe insert into ``raw_prices``.

    Returns ``(raw_price, is_new)``.
    On conflict: returns existing row (caller re-parses if ``parsed_items`` empty).
    """
    content_hash = build_raw_price_content_hash(supplier_id, text)
    stmt = (
        insert(RawPrice)
        .values(
            supplier_id=supplier_id,
            text=text,
            content_hash=content_hash,
            source=source,
            source_post_id=source_post_id,
            source_message_link=source_message_link,
            post_date=post_date,
            source_kind=source_kind,
            source_key=source_key,
            source_revision=source_revision,
            collect_request_id=collect_request_id,
            telegram_message_at=telegram_message_at,
            telegram_edited_at=telegram_edited_at,
            fetched_at=fetched_at,
            supplier_valid_from=supplier_valid_from,
            supplier_valid_until=supplier_valid_until,
            freshness_status=freshness_status,
        )
        .on_conflict_do_nothing(index_elements=["content_hash"])
        .returning(RawPrice.id)
    )
    result = await session.execute(stmt)
    new_id = result.scalar_one_or_none()
    if new_id is not None:
        if source_post_id is not None:
            await session.execute(
                update(ParsedItem)
                .where(
                    ParsedItem.raw_price_id.in_(
                        select(RawPrice.id).where(
                            RawPrice.supplier_id == supplier_id,
                            RawPrice.source_post_id == source_post_id,
                            RawPrice.id != new_id,
                        )
                    )
                )
                .values(condition="superseded:post_edit")
            )
        raw = await session.get(RawPrice, new_id)
        return raw, True

    existing_result = await session.execute(
        select(RawPrice)
        .where(RawPrice.content_hash == content_hash)
        .options(selectinload(RawPrice.parsed_items))
    )
    existing = existing_result.scalar_one_or_none()
    if existing is not None and post_date is not None and existing.post_date is None:
        existing.post_date = _as_utc(post_date)
        await session.flush()
    return existing, False


async def ingest_channel_prices(
    session: AsyncSession,
    *,
    full_history: bool = False,
) -> IngestStats:
    """
    Fetch channel posts for suppliers with ``price_channel_id``.

    Помимо счётчиков возвращает причины, по которым данных нет: утренний джоб
    не имеет права завершаться «ok» молча.
    """
    result = await session.execute(
        select(Supplier).where(
            Supplier.active.is_(True),
            Supplier.price_channel_id.is_not(None),
        )
    )
    suppliers = list(result.scalars().all())
    raw_new = 0
    posts_seen = 0
    posts_without_text = 0

    semaphore = asyncio.Semaphore(5)
    write_lock = asyncio.Lock()

    async def _ingest_supplier_channel(supplier: Supplier) -> tuple[Supplier, Exception | None]:
        nonlocal raw_new, posts_seen, posts_without_text
        channel_id = supplier.price_channel_id
        if channel_id is None:
            return supplier, None
        async with semaphore:
            try:
                settings = get_settings()
                from_ = None if full_history else channel_price_sync_from(supplier, settings.tz)
                max_post_date: datetime | None = None
                fetch_error: Exception | None = None
                for content_type in CHANNEL_PRICE_CONTENT_TYPES:
                    try:
                        async for page in iter_posts(
                            channel_id=int(channel_id),
                            from_=from_,
                            content_type=content_type,
                            page_size=500 if full_history else 100,
                        ):
                            for post in page:
                                posts_seen += 1
                                text_body = (post.raw_text or "").strip()
                                if not text_body:
                                    posts_without_text += 1
                                    continue
                                post_date = _as_utc(post.post_date)
                                if max_post_date is None or post_date > max_post_date:
                                    max_post_date = post_date
                                async with write_lock:
                                    raw, is_new = await insert_raw_price(
                                        session,
                                        supplier_id=supplier.id,
                                        text=text_body,
                                        source="channel_post",
                                        source_kind="channel",
                                        source_post_id=post.post_id,
                                        source_message_link=post.message_link,
                                        post_date=post_date,
                                    )
                                    if is_new and raw is not None:
                                        raw_new += 1
                    except ParserClientError as exc:
                        fetch_error = exc
                if max_post_date is not None:
                    cursor = supplier.last_price_sync_at
                    if cursor is not None and cursor.tzinfo is None:
                        cursor = cursor.replace(tzinfo=UTC)
                    if cursor is None or max_post_date > cursor:
                        async with write_lock:
                            supplier.last_price_sync_at = max_post_date
                            await session.flush()
                return supplier, fetch_error
            except ParserClientError as exc:
                return supplier, exc

    fetch_results = await asyncio.gather(
        *[_ingest_supplier_channel(supplier) for supplier in suppliers]
    )

    degraded = 0
    faults: list[str] = []
    for supplier, fetch_error in fetch_results:
        channel_id = supplier.price_channel_id
        if channel_id is None:
            continue
        if fetch_error is not None:
            degraded += 1
            faults.append(classify_parser_error(fetch_error))
            logger.warning(
                "Parser unavailable for supplier_id={} channel_id={}: {}",
                supplier.id,
                channel_id,
                fetch_error,
            )

    return IngestStats(
        raw_new=raw_new,
        degraded=degraded,
        channels_checked=len(suppliers),
        posts_seen=posts_seen,
        posts_without_text=posts_without_text,
        faults=tuple(faults),
    )


async def ingest_latest_channel_prices(
    session: AsyncSession,
    *,
    latest: int = MANUAL_PRICE_LATEST_POSTS,
) -> LatestIngestResult:
    """Последние N постов канала: тексты склеиваются, один raw на поставщика для LLM."""
    result = await session.execute(
        select(Supplier).where(
            Supplier.active.is_(True),
            Supplier.price_channel_id.is_not(None),
        )
    )
    suppliers = list(result.scalars().all())
    raw_new = 0
    posts_seen = 0
    posts_without_text = 0
    raw_price_ids: list[int] = []
    faults: list[str] = []
    degraded = 0

    for supplier in suppliers:
        channel_id = supplier.price_channel_id
        if channel_id is None:
            continue
        try:
            posts = await get_latest_posts(channel_id=int(channel_id), latest=latest)
        except ParserClientError as exc:
            degraded += 1
            faults.append(classify_parser_error(exc))
            logger.warning(
                "Parser unavailable for supplier_id={} channel_id={}: {}",
                supplier.id,
                channel_id,
                exc,
            )
            continue

        posts_seen += len(posts)
        combined, post_date, source_post_id, message_link = combine_latest_post_texts(
            posts
        )
        if not combined:
            posts_without_text += len(posts)
            continue
        posts_without_text += sum(
            1 for post in posts if not (post.raw_text or "").strip()
        )
        raw, is_new = await insert_raw_price(
            session,
            supplier_id=supplier.id,
            text=combined,
            source="channel_last_messages",
            source_kind="channel",
            source_post_id=source_post_id,
            source_message_link=message_link,
            post_date=post_date,
        )
        if raw is not None:
            raw_price_ids.append(int(raw.id))
        if is_new and raw is not None:
            raw_new += 1

        if post_date is not None:
            cursor = supplier.last_price_sync_at
            if cursor is not None and cursor.tzinfo is None:
                cursor = cursor.replace(tzinfo=UTC)
            if cursor is None or post_date > cursor:
                supplier.last_price_sync_at = post_date
                await session.flush()

    stats = IngestStats(
        raw_new=raw_new,
        degraded=degraded,
        channels_checked=len(suppliers),
        posts_seen=posts_seen,
        posts_without_text=posts_without_text,
        faults=tuple(faults),
    )
    return LatestIngestResult(stats=stats, raw_price_ids=tuple(raw_price_ids))


async def _materialize_parsed_items(
    session: AsyncSession,
    raw: RawPrice,
    parsed: ParsedPriceList,
    *,
    threshold: float,
    condition_tag: str | None = None,
) -> int:
    inserted = 0
    for item in parsed.items:
        condition = item.condition
        if not _item_passes_confidence(item, threshold):
            tag = f"low_confidence:{item.confidence}"
            condition = f"{tag}|{condition}" if condition else tag
        if condition_tag:
            condition = f"{condition_tag}|{condition}" if condition else condition_tag
        model, storage = canonicalize_catalog_fields(item.model, item.storage)
        hierarchy = _hierarchy_columns(item, model=model, storage=storage)
        item_price = Decimal(str(item.price))
        sim = sim_for_materialized_line(raw.text, item_price, item.sim)
        session.add(
            ParsedItem(
                raw_price_id=raw.id,
                sku_key=canonical_sku_key(
                    model=model,
                    storage=storage,
                    color=item.color,
                    region=item.region,
                    sim=sim,
                    strict=True,
                ),
                model=model,
                brand=hierarchy["brand"],
                family=hierarchy["family"],
                generation=hierarchy["generation"],
                variant=hierarchy["variant"],
                storage=storage,
                color=item.color,
                region=item.region,
                sim=sim,
                condition=condition,
                price=Decimal(str(item.price)),
                currency=item.currency or "RUB",
            )
        )
        inserted += 1
    if inserted:
        await session.flush()
    return inserted


async def _materialize_with_fallback(
    session: AsyncSession,
    raw: RawPrice,
    parsed: ParsedPriceList | None,
    *,
    threshold: float,
) -> tuple[int, int, int]:
    """Разобрать raw_price; пустой LLM при ценах в тексте — построчный regex-резерв.

    Возвращает (вставлено, постов с пустым LLM, строк резерва). Резерв не
    кэшируется: пост с ценами, но без распознанных строк, на следующем прогоне
    снова попробует LLM.
    """
    if parsed is not None and parsed.items:
        inserted = await _materialize_parsed_items(session, raw, parsed, threshold=threshold)
        return inserted, 0, 0
    if count_price_like_tokens(raw.text) <= 0:
        return 0, 0, 0
    fallback_items = regex_fallback_line_items(raw.text)
    if not fallback_items:
        return 0, 1, 0
    rows = await _materialize_parsed_items(
        session,
        raw,
        ParsedPriceList(items=fallback_items),
        threshold=threshold,
        condition_tag="regex_fallback",
    )
    return rows, 1, rows


async def parse_pending_raw_prices(
    session: AsyncSession,
    *,
    include_history: bool = False,
) -> ParseStats:
    """
    Parse today's raw_prices that still lack parsed_items.

    D2: low-confidence items are stored with a condition tag and skipped in aggregation.
    Пустой ответ LLM при ценах в тексте уходит в построчный regex-резерв с тегом
    ``regex_fallback``. Returns ParseStats with materialised rows and fallback counters.
    """
    settings = get_settings()
    day_start = _today_start_utc(settings.tz)
    threshold = settings.confidence_threshold
    concurrency = max(1, int(settings.morning_price_llm_concurrency))
    inserted = 0
    llm_empty_with_tokens = 0
    regex_fallback_rows = 0
    last_id = 0

    while True:
        conditions = [
            RawPrice.id > last_id,
            ~RawPrice.parsed_items.any(),
        ]
        if not include_history:
            conditions.append(RawPrice.received_at >= day_start)
        result = await session.execute(
            select(RawPrice)
            .where(*conditions)
            .options(selectinload(RawPrice.parsed_items))
            .order_by(RawPrice.id.asc())
            .limit(RAW_PRICE_PARSE_BATCH)
        )
        batch = list(result.scalars().all())
        if not batch:
            break
        last_id = int(batch[-1].id)

        cached_pairs: list[tuple[RawPrice, ParsedPriceList | None]] = []
        pending_llm: list[RawPrice] = []
        for raw in batch:
            cached = await get_cached(session, kind="price_list", raw_text=raw.text)
            if cached is not None:
                parsed = validate_price_list_payload(cached)
                cached_pairs.append((raw, parsed if parsed is not None and parsed.items else None))
                continue
            pending_llm.append(raw)

        semaphore = asyncio.Semaphore(concurrency)

        async def _parse_uncached(
            raw: RawPrice, semaphore: asyncio.Semaphore = semaphore
        ) -> tuple[RawPrice, ParsedPriceList | None]:
            async with semaphore:
                llm = get_llm_client()
                try:
                    parsed = await llm.parse_price_list(raw.text)
                except LLMProviderError as exc:
                    logger.warning("LLM parse_price_list failed: {}", exc)
                    return raw, None
                return raw, parsed

        llm_pairs = await asyncio.gather(*[_parse_uncached(raw) for raw in pending_llm])
        for raw, llm_parsed in llm_pairs:
            if llm_parsed is None or not llm_parsed.items:
                # Пустой результат не кэшируем: пост попробует LLM снова.
                cached_pairs.append((raw, None))
                continue
            await set_cached(
                session,
                kind="price_list",
                raw_text=raw.text,
                result_json=llm_parsed.model_dump(mode="json"),
                model_used=settings.llm_model or settings.llm_provider,
            )
            cached_pairs.append((raw, llm_parsed))

        for raw, pair in cached_pairs:
            row_inserted, row_empty, row_fallback = await _materialize_with_fallback(
                session, raw, pair, threshold=threshold
            )
            inserted += row_inserted
            llm_empty_with_tokens += row_empty
            regex_fallback_rows += row_fallback

        if include_history:
            # Таймаут полного прогона не должен терять уже оплаченную работу LLM.
            await session.commit()

    return ParseStats(inserted, llm_empty_with_tokens, regex_fallback_rows)


async def parse_raw_prices_for_ids(
    session: AsyncSession,
    raw_price_ids: list[int] | tuple[int, ...],
) -> ParseStats:
    """Разобрать только указанные raw_prices (без сканирования всей истории)."""
    if not raw_price_ids:
        return ParseStats(0, 0, 0)
    settings = get_settings()
    threshold = settings.confidence_threshold
    concurrency = max(1, int(settings.morning_price_llm_concurrency))
    inserted = 0
    llm_empty_with_tokens = 0
    regex_fallback_rows = 0
    result = await session.execute(
        select(RawPrice)
        .where(RawPrice.id.in_(tuple(raw_price_ids)))
        .where(~RawPrice.parsed_items.any())
        .options(selectinload(RawPrice.parsed_items))
        .order_by(RawPrice.id.asc())
    )
    batch = list(result.scalars().all())
    if not batch:
        return ParseStats(0, 0, 0)

    cached_pairs: list[tuple[RawPrice, ParsedPriceList | None]] = []
    pending_llm: list[RawPrice] = []
    for raw in batch:
        cached = await get_cached(session, kind="price_list", raw_text=raw.text)
        if cached is not None:
            parsed = validate_price_list_payload(cached)
            cached_pairs.append((raw, parsed if parsed is not None and parsed.items else None))
            continue
        pending_llm.append(raw)

    semaphore = asyncio.Semaphore(concurrency)

    async def _parse_uncached(
        raw: RawPrice, semaphore: asyncio.Semaphore = semaphore
    ) -> tuple[RawPrice, ParsedPriceList | None]:
        async with semaphore:
            llm = get_llm_client()
            try:
                parsed = await llm.parse_price_list(raw.text)
            except LLMProviderError as exc:
                logger.warning("LLM parse_price_list failed: {}", exc)
                return raw, None
            return raw, parsed

    llm_pairs = await asyncio.gather(*[_parse_uncached(raw) for raw in pending_llm])
    for raw, llm_parsed in llm_pairs:
        if llm_parsed is None or not llm_parsed.items:
            cached_pairs.append((raw, None))
            continue
        await set_cached(
            session,
            kind="price_list",
            raw_text=raw.text,
            result_json=llm_parsed.model_dump(mode="json"),
            model_used=settings.llm_model or settings.llm_provider,
        )
        cached_pairs.append((raw, llm_parsed))

    for raw, pair in cached_pairs:
        row_inserted, row_empty, row_fallback = await _materialize_with_fallback(
            session, raw, pair, threshold=threshold
        )
        inserted += row_inserted
        llm_empty_with_tokens += row_empty
        regex_fallback_rows += row_fallback
    await session.commit()
    return ParseStats(inserted, llm_empty_with_tokens, regex_fallback_rows)


_AGGREGATE_ORDERS = {
    "cheapest": "pi.price ASC, pi.id ASC",
    "highest": "pi.price DESC, pi.id DESC",
    "newest": "rp.post_date DESC NULLS LAST, rp.id DESC, pi.id DESC",
}


def _aggregate_rows_sql(*, scope_sql: str, mode: str) -> str:
    """Один sku_key — одна строка: победитель и второе предложение.

    Клиенту уходит максимальная цена (``highest``). Вторая строка — более дешёвая:
    её видит сотрудник, в публичный прайс она не попадает. ``newest`` оставляет
    самый свежий пост, ``cheapest`` — сравнение двух цен.
    """
    order_sql = _AGGREGATE_ORDERS[mode]
    return f"""
        WITH ranked_items AS (
            SELECT
                pi.id,
                pi.sku_key,
                pi.model,
                pi.brand,
                pi.family,
                pi.generation,
                pi.variant,
                pi.storage,
                pi.color,
                pi.region,
                pi.sim,
                pi.price,
                pi.currency,
                (pi.condition LIKE 'regex_fallback%') AS is_regex_fallback,
                rp.id AS raw_price_id,
                rp.supplier_id,
                rp.post_date AS source_post_date,
                rp.source_message_link,
                rp.source_kind,
                rp.source_key,
                s.name AS supplier_name,
                s.price_channel_username,
                ROW_NUMBER() OVER (
                    PARTITION BY pi.sku_key, pi.currency
                    ORDER BY {order_sql}
                ) AS rn
            FROM parsed_items pi
            JOIN raw_prices rp ON rp.id = pi.raw_price_id
            JOIN suppliers s ON s.id = rp.supplier_id
            WHERE pi.currency = 'RUB'
              AND COALESCE(pi.condition, '') NOT LIKE 'low_confidence:%'
              AND COALESCE(pi.condition, '') NOT LIKE 'superseded:%'
              AND {scope_sql}
        )
        SELECT
            w.sku_key,
            w.id AS parsed_item_id,
            w.model,
            w.brand,
            w.family,
            w.generation,
            w.variant,
            w.storage,
            w.color,
            w.region,
            w.sim,
            w.price AS min_price,
            w.currency,
            w.is_regex_fallback AS regex_fallback,
            w.raw_price_id,
            w.supplier_id,
            w.supplier_name,
            w.price_channel_username,
            w.source_post_date,
            w.source_message_link,
            w.source_kind,
            w.source_key,
            alt.price AS alt_price,
            alt.supplier_name AS alt_supplier_name,
            alt.price_channel_username AS alt_price_channel_username
        FROM ranked_items w
        LEFT JOIN ranked_items alt
            ON alt.sku_key = w.sku_key AND alt.currency = w.currency AND alt.rn = 2
        WHERE w.rn = 1
        ORDER BY w.sku_key
    """


async def aggregate_today(session: AsyncSession) -> list[dict[str, Any]]:
    """Максимальная цена за сегодня по ``(sku_key, currency)``. В черновик идёт только RUB."""
    day_start = _today_start_utc(get_settings().tz)
    day_end = day_start + timedelta(days=1)
    # Канал и ручной /price не имеют telegram_message_at и остаются на received_at.
    # Снимок бота с датой Telegram не из сегодняшнего дня в цену дня не входит.
    scope = """
        rp.received_at >= :day_start
        AND (
            rp.telegram_message_at IS NULL
            OR (
                rp.telegram_message_at >= :day_start
                AND rp.telegram_message_at < :day_end
                AND COALESCE(rp.freshness_status, '') <> 'stale'
            )
        )
    """
    sql = text(_aggregate_rows_sql(scope_sql=scope, mode="highest"))
    result = await session.execute(sql, {"day_start": day_start, "day_end": day_end})
    return [dict(row) for row in result.mappings().all()]


async def aggregate_latest(session: AsyncSession) -> list[dict[str, Any]]:
    """
    Full-history aggregation: newest post wins per ``(sku_key, currency)``.

    Same row shape as ``aggregate_today`` (``price AS min_price``); RUB only.
    """
    sql = text(_aggregate_rows_sql(scope_sql="TRUE", mode="newest"))
    result = await session.execute(sql)
    return [dict(row) for row in result.mappings().all()]


async def aggregate_from_raw_price_ids(
    session: AsyncSession,
    raw_price_ids: list[int] | tuple[int, ...],
    *,
    mode: str = "newest",
) -> list[dict[str, Any]]:
    """Цена по sku только среди переданных raw_prices (ручной прайс).

    ``highest`` — то, что попадает в прайс: максимальная закупка. ``cheapest``
    остаётся для сравнения двух цен в одном наборе.
    """
    if not raw_price_ids:
        return []
    sql = text(
        _aggregate_rows_sql(scope_sql="rp.id = ANY(:raw_price_ids)", mode=mode)
    )
    result = await session.execute(
        sql,
        {"raw_price_ids": list(raw_price_ids)},
    )
    return [dict(row) for row in result.mappings().all()]


def _row_channel_label(
    row: dict[str, Any],
    *,
    name_key: str,
    username_key: str,
) -> str | None:
    """Название канала-источника цены: @username, без него — имя поставщика."""
    handle = str(row.get(username_key) or "").strip()
    if handle and not handle.startswith("@"):
        handle = f"@{handle}"
    return handle or str(row.get(name_key) or "").strip() or None


def build_draft_items(
    aggregated: list[dict[str, Any]],
    rules: list[MarkupRule],
    default_markup: Decimal,
) -> list[dict[str, Any]]:
    """Build public-safe draft items with markup applied.

    Только публичные поля: закуп, канал и наценку владелец видит из
    ``review_sources`` (см. ``build_review_sources``).
    """
    draft_items: list[dict[str, Any]] = []
    for row in aggregated:
        min_price = Decimal(str(row["min_price"]))
        product = {
            "model": row.get("model"),
            "storage": row.get("storage"),
        }
        markup = get_markup(product, rules, default=default_markup)
        if markup.is_fallback:
            continue
        our_price = min_price + markup.markup
        title = format_sku_title(
            model=row.get("model"),
            storage=row.get("storage"),
            color=row.get("color"),
            region=row.get("region"),
            sim=row.get("sim"),
        )
        draft_items.append(
            {
                "sku_key": row["sku_key"],
                "title": title,
                "our_price": str(our_price.quantize(Decimal("0.01"))),
                "currency": "RUB",
            }
        )
    return draft_items


@dataclass(frozen=True)
class ApprovedPriceListMatch:
    draft_id: int
    sku_key: str
    client_price: Decimal
    purchase_price: Decimal
    supplier_id: int | None = None


@dataclass(frozen=True)
class PriceListLookup:
    """Результат мгновенного поиска цены в утверждённом прайсе."""

    match: ApprovedPriceListMatch | None
    reason: Reason | None = None
    draft_id: int | None = None
    draft_age_hours: float | None = None


_APPROVED_DRAFT_STATUSES_LOOKUP = ("approved", "approved_partial", "approved_queued")


async def _fetch_latest_approved_draft(session: AsyncSession) -> PriceListDraft | None:
    return await session.scalar(
        select(PriceListDraft)
        .where(PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES_LOOKUP))
        .order_by(PriceListDraft.approved_at.desc().nulls_last(), PriceListDraft.id.desc())
        .limit(1)
    )


@dataclass(frozen=True)
class ApprovedPriceListSnapshot:
    """Один снимок утверждённого прайса на операцию (без повторного чтения БД)."""

    draft_id: int | None
    draft_age_hours: float | None
    purchase_by_sku: dict[str, Any]
    supplier_by_sku: dict[str, int | None]
    items_by_exact_sku: dict[str, dict[str, Any]]
    bridged_rows: tuple[tuple[str, dict[str, Any], str], ...]

    @classmethod
    def empty(cls) -> ApprovedPriceListSnapshot:
        return cls(None, None, {}, {}, {}, ())

    @classmethod
    def from_draft(cls, draft: PriceListDraft, moment: datetime) -> ApprovedPriceListSnapshot:
        approved_at = draft.approved_at
        age_hours: float | None = None
        if approved_at is not None:
            approved_moment = (
                approved_at if approved_at.tzinfo else approved_at.replace(tzinfo=UTC)
            )
            age_hours = (moment - approved_moment).total_seconds() / 3600
        purchase_by_sku: dict[str, Any] = {}
        supplier_by_sku: dict[str, int | None] = {}
        for row in draft.review_sources or []:
            if isinstance(row, dict) and row.get("sku_key"):
                key = str(row["sku_key"])
                purchase_by_sku[key] = row.get("purchase")
                supplier_by_sku[key] = row.get("supplier_id")
        items_by_exact: dict[str, dict[str, Any]] = {}
        bridged: list[tuple[str, dict[str, Any], str]] = []
        for item in draft.items if isinstance(draft.items, list) else []:
            if not isinstance(item, dict):
                continue
            sku_key = str(item.get("sku_key") or "")
            if not sku_key:
                continue
            items_by_exact[sku_key] = item
            parts = sku_key.split("|")
            if len(parts) != 5:
                continue
            canonical = bridge_parsed_to_canonical(
                model=parts[0],
                storage=parts[1] or None,
                color=parts[2] or None,
                region=parts[3] or None,
                sim=parts[4] or None,
            )
            if canonical is not None:
                bridged.append((sku_key, item, canonical))
        return cls(
            draft.id,
            age_hours,
            purchase_by_sku,
            supplier_by_sku,
            items_by_exact,
            tuple(bridged),
        )

    def lookup(
        self,
        *,
        canonical_sku_key: str,
        price_list_sku_key: str | None = None,
    ) -> PriceListLookup:
        exact_sku_key = (price_list_sku_key or "").strip() or None
        if not canonical_sku_key and not exact_sku_key:
            return PriceListLookup(match=None, reason=Reason("sku_unparsable"))
        if self.draft_id is None:
            return PriceListLookup(match=None, reason=Reason("no_approved_price_list"))

        matches: list[ApprovedPriceListMatch] = []
        sku_in_draft = False

        def _try_item(sku_key: str, item: dict[str, Any]) -> None:
            nonlocal sku_in_draft
            sku_in_draft = True
            try:
                client_price = Decimal(str(item["our_price"]))
                purchase_raw = self.purchase_by_sku.get(sku_key)
                if purchase_raw is None:
                    return
                purchase = Decimal(str(purchase_raw))
            except (KeyError, InvalidOperation):
                return
            matches.append(
                ApprovedPriceListMatch(
                    draft_id=int(self.draft_id),
                    sku_key=sku_key,
                    client_price=client_price,
                    purchase_price=purchase,
                    supplier_id=self.supplier_by_sku.get(sku_key),
                )
            )

        if exact_sku_key:
            item = self.items_by_exact_sku.get(exact_sku_key)
            if item is not None:
                _try_item(exact_sku_key, item)
        else:
            for sku_key, item, canonical in self.bridged_rows:
                if not request_covers_price_key(canonical_sku_key, canonical):
                    continue
                _try_item(sku_key, item)

        if matches:
            return PriceListLookup(
                match=max(matches, key=lambda match: match.client_price),
                reason=None,
                draft_id=self.draft_id,
                draft_age_hours=self.draft_age_hours,
            )
        if not sku_in_draft:
            return PriceListLookup(
                match=None,
                reason=Reason("sku_not_in_price_list"),
                draft_id=self.draft_id,
                draft_age_hours=self.draft_age_hours,
            )
        return PriceListLookup(
            match=None,
            reason=Reason("sku_no_purchase_source"),
            draft_id=self.draft_id,
            draft_age_hours=self.draft_age_hours,
        )


async def load_approved_price_list_snapshot(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    bypass_cache: bool = False,
) -> ApprovedPriceListSnapshot:
    if not bypass_cache:
        from app.services.approved_price_list_cache import (
            get_cached_approved_price_list_snapshot,
        )

        return await get_cached_approved_price_list_snapshot(session, now=now)
    moment = now or datetime.now(UTC)
    draft = await _fetch_latest_approved_draft(session)
    if draft is None or not draft.review_sources:
        return ApprovedPriceListSnapshot.empty()
    return ApprovedPriceListSnapshot.from_draft(draft, moment)


async def lookup_approved_price_list(
    session: AsyncSession,
    *,
    canonical_sku_key: str,
    price_list_sku_key: str | None = None,
    now: datetime | None = None,
    snapshot: ApprovedPriceListSnapshot | None = None,
) -> PriceListLookup:
    """Точный поиск в последнем утверждённом прайсе + код причины промаха."""
    if snapshot is not None:
        return snapshot.lookup(
            canonical_sku_key=canonical_sku_key,
            price_list_sku_key=price_list_sku_key,
        )
    moment = now or datetime.now(UTC)
    loaded = await load_approved_price_list_snapshot(session, now=moment, bypass_cache=False)
    return loaded.lookup(
        canonical_sku_key=canonical_sku_key,
        price_list_sku_key=price_list_sku_key,
    )


async def find_approved_price_list_price(
    session: AsyncSession,
    *,
    canonical_sku_key: str,
    price_list_sku_key: str | None = None,
    now: datetime | None = None,
    snapshot: ApprovedPriceListSnapshot | None = None,
) -> ApprovedPriceListMatch | None:
    """Exact lookup in the latest approved price list, without guessing attrs."""
    lookup = await lookup_approved_price_list(
        session,
        canonical_sku_key=canonical_sku_key,
        price_list_sku_key=price_list_sku_key,
        now=now,
        snapshot=snapshot,
    )
    return lookup.match


@dataclass(frozen=True)
class ParserPriceMatch:
    sku_key: str
    client_price: Decimal
    purchase_price: Decimal
    supplier_id: int | None = None
    supplier_name: str = ""


@dataclass(frozen=True)
class TodayParserPrice:
    """Дорогая цена уходит клиенту, более дешёвые остаются для чата с ботом."""

    chosen: ParserPriceMatch
    cheaper: tuple[ParserPriceMatch, ...]


_TODAY_PARSER_OFFERS_SQL = """
    SELECT
        pi.sku_key,
        pi.model,
        pi.storage,
        pi.color,
        pi.region,
        pi.sim,
        pi.price,
        rp.supplier_id,
        s.name AS supplier_name,
        s.price_channel_username
    FROM parsed_items pi
    JOIN raw_prices rp ON rp.id = pi.raw_price_id
    JOIN suppliers s ON s.id = rp.supplier_id
    WHERE pi.currency = 'RUB'
      AND COALESCE(pi.condition, '') NOT LIKE 'low_confidence:%'
      AND COALESCE(pi.condition, '') NOT LIKE 'superseded:%'
      AND rp.received_at >= :day_start
      AND (
          rp.telegram_message_at IS NULL
          OR (
              rp.telegram_message_at >= :day_start
              AND rp.telegram_message_at < :day_end
              AND COALESCE(rp.freshness_status, '') <> 'stale'
          )
      )
"""


async def find_today_parser_price(
    session: AsyncSession,
    *,
    canonical_sku_key: str,
) -> TodayParserPrice | None:
    """Сегодняшние цены парсера на точный SKU: клиенту самая дорогая, с наценкой."""
    if not canonical_sku_key:
        return None
    settings = get_settings()
    day_start = _today_start_utc(settings.tz)
    day_end = day_start + timedelta(days=1)
    rows = (
        await session.execute(
            text(_TODAY_PARSER_OFFERS_SQL),
            {"day_start": day_start, "day_end": day_end},
        )
    ).mappings().all()
    rules = await load_rules(session)
    matches: list[ParserPriceMatch] = []
    for row in rows:
        canonical = bridge_parsed_to_canonical(
            model=row.get("model"),
            storage=row.get("storage"),
            color=row.get("color"),
            region=row.get("region"),
            sim=row.get("sim"),
        )
        if canonical is None or not request_covers_price_key(canonical_sku_key, canonical):
            continue
        try:
            purchase = Decimal(str(row["price"]))
        except (KeyError, InvalidOperation):
            continue
        markup = get_markup(
            {"model": row.get("model"), "storage": row.get("storage")},
            rules,
            default=settings.default_markup,
        )
        supplier_raw = row.get("supplier_id")
        label = _row_channel_label(
            dict(row), name_key="supplier_name", username_key="price_channel_username"
        )
        matches.append(
            ParserPriceMatch(
                sku_key=str(row.get("sku_key") or ""),
                purchase_price=purchase,
                client_price=(purchase + markup.markup).quantize(Decimal("0.01")),
                supplier_id=int(supplier_raw) if supplier_raw is not None else None,
                supplier_name=label or "",
            )
        )
    if not matches:
        return None
    chosen = max(matches, key=lambda match: (match.purchase_price, match.supplier_id or 0))
    cheaper = tuple(
        sorted(
            (
                match
                for match in matches
                if match is not chosen and match.purchase_price < chosen.purchase_price
            ),
            key=lambda match: (match.purchase_price, match.supplier_name),
        )
    )
    return TodayParserPrice(chosen=chosen, cheaper=cheaper)


def _amount(value: Any) -> str | None:
    if value is None:
        return None
    return str(Decimal(str(value)).quantize(Decimal("0.01")))


def build_review_sources(
    aggregated: list[dict[str, Any]],
    draft_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Откуда взялась каждая строка черновика: максимальный закуп и кто дешевле.

    Хранится отдельно от ``items``: клиентский прайс остаётся без закупа и без
    имени того, у кого дешевле.
    """
    pending = {item["sku_key"]: item for item in draft_items}
    review: list[dict[str, Any]] = []
    for row in aggregated:
        item = pending.pop(row.get("sku_key"), None)
        if item is None:
            continue
        purchase = _amount(row.get("min_price"))
        our_price = item.get("our_price")
        review.append(
            {
                "sku_key": row.get("sku_key"),
                "title": item.get("title"),
                "supplier_id": row.get("supplier_id"),
                "our_price": our_price,
                "channel": _row_channel_label(
                    row, name_key="supplier_name", username_key="price_channel_username"
                ),
                "purchase": purchase,
                "alt_channel": _row_channel_label(
                    row,
                    name_key="alt_supplier_name",
                    username_key="alt_price_channel_username",
                ),
                "alt_purchase": _amount(row.get("alt_price")),
                "source": "regex" if row.get("regex_fallback") else "llm",
                "markup": (
                    _amount(Decimal(str(our_price)) - Decimal(purchase))
                    if our_price is not None and purchase is not None
                    else None
                ),
            }
        )
    return review


def build_full_history_draft_items(
    aggregated: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Manual full-history draft: supplier price as-is, no markup."""
    draft_items: list[dict[str, Any]] = []
    for row in aggregated:
        price = Decimal(str(row["min_price"])).quantize(Decimal("0.01"))
        title = format_sku_title(
            model=row.get("model"),
            storage=row.get("storage"),
            color=row.get("color"),
            region=row.get("region"),
            sim=row.get("sim"),
        )
        draft_items.append(
            {
                "sku_key": row["sku_key"],
                "title": title,
                "our_price": str(price),
                "currency": "RUB",
            }
        )
    return draft_items


async def count_unparsed_raw_prices_today(session: AsyncSession) -> int:
    """Сегодняшние raw_prices без parsed_items — сколько ждёт разбора LLM."""
    day_start = _today_start_utc(get_settings().tz)
    result = await session.execute(
        select(func.count(RawPrice.id)).where(
            RawPrice.received_at >= day_start,
            ~RawPrice.parsed_items.any(),
        )
    )
    return int(result.scalar_one())


async def count_unparsed_raw_prices_all(session: AsyncSession) -> int:
    result = await session.execute(
        select(func.count(RawPrice.id)).where(~RawPrice.parsed_items.any())
    )
    return int(result.scalar_one())


async def count_low_confidence_items_all(session: AsyncSession) -> int:
    result = await session.execute(
        select(func.count(ParsedItem.id)).where(
            ParsedItem.condition.like("low_confidence:%")
        )
    )
    return int(result.scalar_one())


async def count_low_confidence_items_today(session: AsyncSession) -> int:
    """Сегодняшние parsed_items, отброшенные агрегатором из-за low confidence."""
    day_start = _today_start_utc(get_settings().tz)
    result = await session.execute(
        select(func.count(ParsedItem.id))
        .join(RawPrice, RawPrice.id == ParsedItem.raw_price_id)
        .where(
            RawPrice.received_at >= day_start,
            ParsedItem.condition.like("low_confidence:%"),
        )
    )
    return int(result.scalar_one())


async def count_unbound_price_channels(session: AsyncSession) -> int:
    """Каналы реестра парсера, не привязанные ни к одному поставщику.

    Без привязки у поста нет ``supplier_id``, поэтому такие цены молча не
    участвуют в прайсе — владельцу нужен счётчик, а не тишина.
    """
    try:
        channels = await list_channels()
    except Exception as exc:  # проба не имеет права ронять алерт вместо причины
        logger.warning("Price channel registry probe failed: {}", exc)
        return 0
    result = await session.execute(
        select(Supplier.price_channel_id).where(Supplier.price_channel_id.is_not(None))
    )
    bound = {int(value) for value in result.scalars().all() if value is not None}
    return sum(
        1
        for ch in channels
        if ch.is_active
        and ch.status == "active"
        and ch.channel_id is not None
        and int(ch.channel_id) not in bound
    )


async def count_stale_bound_channels(session: AsyncSession) -> int:
    """Привязанные каналы, откуда не было свежих постов за сегодня."""
    day_start = _today_start_utc(get_settings().tz)
    result = await session.execute(
        select(func.count(Supplier.id)).where(
            Supplier.active.is_(True),
            Supplier.price_channel_id.is_not(None),
            or_(
                Supplier.last_price_sync_at.is_(None),
                Supplier.last_price_sync_at < day_start,
            ),
        )
    )
    return int(result.scalar_one())


async def count_non_rub_items(
    session: AsyncSession,
    *,
    raw_price_ids: list[int] | tuple[int, ...] | None = None,
) -> int:
    """Позиции не в RUB в окне прогона. Агрегатор их не берёт, счётчик остаётся видимым."""
    stmt = (
        select(func.count(ParsedItem.id))
        .join(RawPrice, RawPrice.id == ParsedItem.raw_price_id)
        .where(ParsedItem.currency != "RUB")
    )
    if raw_price_ids is not None:
        stmt = stmt.where(RawPrice.id.in_(list(raw_price_ids)))
    else:
        stmt = stmt.where(RawPrice.received_at >= _today_start_utc(get_settings().tz))
    return int((await session.execute(stmt)).scalar_one())


async def count_non_rub_items_today(session: AsyncSession) -> int:
    """Сегодняшние позиции не в RUB: агрегатор их отбрасывает."""
    return await count_non_rub_items(session)


def _product_markup_phrase(row: dict[str, Any]) -> str:
    return format_sku_title(
        model=row.get("model"),
        storage=row.get("storage"),
        color=None,
        region=None,
        sim=None,
    )


async def collect_unknown_markup_products(
    session: AsyncSession,
    aggregated: list[dict[str, Any]],
    rules: list[MarkupRule],
) -> list[MarkupRule]:
    """Create markup rules for parsed products that have no fixed markup yet."""
    await retire_shadowed_custom_rules(session)
    fresh = await load_rules(session)
    if fresh:
        rules = fresh
    settings = get_settings()
    day_start = _today_start_utc(settings.tz)
    now = datetime.now(UTC)
    prompted: list[MarkupRule] = []
    seen_keys: set[str] = set()
    for row in aggregated:
        product = {"model": row.get("model"), "storage": row.get("storage")}
        if not get_markup(product, rules, default=settings.default_markup).is_fallback:
            continue
        phrase = _product_markup_phrase(row)
        if not phrase or phrase == "—":
            continue
        try:
            rule = await ensure_markup_rule_for_product(session, phrase=phrase)
        except ValueError:
            continue
        if not rule.rule_key or rule.rule_key in seen_keys:
            continue
        seen_keys.add(rule.rule_key)
        if rule.markup_fixed is not None:
            continue
        if rule.updated_at is not None and rule.updated_at >= day_start:
            continue
        rule.updated_at = now
        prompted.append(rule)
    if prompted:
        await session.flush()
        invalidate_markup_rules_cache()
    return prompted


def _draft_items_fingerprint(items: list[dict[str, Any]]) -> str:
    canonical = json.dumps(items, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _find_today_approved_draft(session: AsyncSession) -> PriceListDraft | None:
    settings = get_settings()
    day_start = _today_start_utc(settings.tz)
    return await session.scalar(
        select(PriceListDraft)
        .where(
            PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES_LOOKUP),
            PriceListDraft.generated_at >= day_start,
        )
        .order_by(PriceListDraft.approved_at.desc().nulls_last(), PriceListDraft.id.desc())
        .limit(1)
    )


async def _find_identical_pending_draft(
    session: AsyncSession,
    items: list[dict[str, Any]],
) -> PriceListDraft | None:
    """D4: reuse pending draft with identical items generated today."""
    settings = get_settings()
    day_start = _today_start_utc(settings.tz)
    fingerprint = _draft_items_fingerprint(items)

    result = await session.execute(
        select(PriceListDraft).where(
            PriceListDraft.status.in_(
                ("pending", "stored", *_APPROVED_DRAFT_STATUSES)
            ),
            PriceListDraft.generated_at >= day_start,
        )
    )
    for draft in result.scalars().all():
        existing = draft.items if isinstance(draft.items, list) else []
        if _draft_items_fingerprint(existing) == fingerprint:
            return draft
    return None


def _resolve_approval_chat_ids() -> list[int]:
    return get_settings().price_approval_chat_id_list


async def is_price_command_chat(session: AsyncSession, chat_id: int) -> bool:
    """True when chat receives morning price draft notifications."""
    destinations = await resolve_price_draft_destinations(session)
    return chat_id in destinations


def _price_draft_keyboard(draft_id: int) -> dict[str, Any]:
    return inline_keyboard(
        [
            [
                button(
                    "✅ Утвердить",
                    cd=CallbackData(namespace="price", action="approve", arg=draft_id),
                ),
                button(
                    "❌ Отклонить",
                    cd=CallbackData(namespace="price", action="reject", arg=draft_id),
                ),
            ]
        ]
    )


async def resolve_price_draft_destinations(session: AsyncSession) -> list[int]:
    """Env approval chats plus every owner with ``dm_ok`` (deduped, env first)."""
    ids: list[int] = []
    seen: set[int] = set()
    for chat_id in _resolve_approval_chat_ids():
        if chat_id not in seen:
            seen.add(chat_id)
            ids.append(chat_id)
    result = await session.execute(
        select(Owner.telegram_id).where(Owner.dm_ok.is_(True))
    )
    for telegram_id in result.scalars().all():
        chat_id = int(telegram_id)
        if chat_id not in seen:
            seen.add(chat_id)
            ids.append(chat_id)
    return ids


class PriceDelta(NamedTuple):
    """Текст изменений, число неизменившихся позиций и есть ли прошлый прайс."""

    lines: str
    unchanged: int
    has_baseline: bool


def _rows_by_sku(rows: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if isinstance(row, dict) and row.get("sku_key"):
            indexed[str(row["sku_key"])] = row
    return indexed


def _price_decimal(row: dict[str, Any]) -> Decimal | None:
    raw = row.get("our_price")
    if raw is None:
        return None
    try:
        return Decimal(str(raw)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _shown_price(row: dict[str, Any]) -> str:
    raw = row.get("our_price")
    if raw is None:
        return "—"
    return format_rub_amount(raw)


def format_price_delta(
    items: list[dict[str, Any]] | None,
    previous_items: list[dict[str, Any]] | None,
    review: list[dict[str, Any]] | None = None,
) -> PriceDelta:
    """Сравнение с последним утверждённым прайсом. Без базы — весь текущий список."""
    current = _rows_by_sku(items)
    if previous_items is None:
        lines = [
            f"{row.get('title') or sku} — {_shown_price(row)}"
            for sku, row in current.items()
        ]
        body = "Первый прайс.\n" + ("\n".join(lines) if lines else "—")
        return PriceDelta(body, 0, False)

    previous = _rows_by_sku(previous_items)
    review_by_sku = _rows_by_sku(review)
    changed: list[str] = []
    unchanged = 0
    for sku, row in current.items():
        title = str(row.get("title") or sku)
        old = previous.get(sku)
        if old is None:
            changed.append(f"{title} — новая — {_shown_price(row)}")
            continue
        if _price_decimal(row) == _price_decimal(old):
            unchanged += 1
            continue
        line = f"{title} — было {_shown_price(old)} — стало {_shown_price(row)}"
        source = review_by_sku.get(sku) or {}
        channel = source.get("channel")
        purchase = source.get("purchase")
        if channel and purchase is not None:
            line = f"{line} ({channel}: закуп {format_rub_amount(purchase)})"
        changed.append(line)
    for sku, old in previous.items():
        if sku in current:
            continue
        title = str(old.get("title") or sku)
        changed.append(f"{title} — снята — было {_shown_price(old)}")
    body = "\n".join(changed) if changed else "Изменений нет."
    return PriceDelta(f"{body}\nБез изменений: {unchanged}", unchanged, True)


_APPROVED_DRAFT_STATUSES = ("approved", "approved_partial", "approved_queued")
_PUBLISHED_OUTCOMES = frozenset(_APPROVED_DRAFT_STATUSES)


async def latest_approved_draft_items(
    session: AsyncSession,
) -> list[dict[str, Any]] | None:
    """Позиции последнего утверждённого прайса. ``None`` — такого прайса нет."""
    draft = await session.scalar(
        select(PriceListDraft)
        .where(PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES))
        .order_by(PriceListDraft.approved_at.desc().nulls_last(), PriceListDraft.id.desc())
        .limit(1)
    )
    if draft is None:
        return None
    return draft.items if isinstance(draft.items, list) else []


async def draft_change_block(session: AsyncSession, draft: PriceListDraft) -> str:
    items = draft.items if isinstance(draft.items, list) else []
    review = draft.review_sources if isinstance(draft.review_sources, list) else None
    previous = await latest_approved_draft_items(session)
    return format_price_delta(items, previous, review).lines


def format_collected_price_lines(
    review: list[dict[str, Any]] | None,
    items: list[dict[str, Any]] | None,
) -> str:
    """Товар — цена поставщика — цена после наценки."""
    rows = review or items or []
    lines: list[str] = []
    for row in rows:
        title = row.get("title") or row.get("sku_key") or "—"
        purchase = row.get("purchase")
        our = row.get("our_price")
        left = format_rub_amount(purchase) if purchase is not None else "—"
        right = format_rub_amount(our) if our is not None else "—"
        lines.append(f"{title} — {left} — {right}")
    return "\n".join(lines)


COLLECTED_PRICES_EMPTY = (
    "Утверждённого прайса нет. Сначала соберите ленты."
)
_COLLECTED_PAGE_CHARS = 3500


async def send_collected_prices(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    *,
    namespace: str = "admin",
    message_id: int | None = None,
    category_arg: int | None = None,
    page: int = 0,
    path: str | None = None,
    actor_telegram_id: int | None = None,
) -> None:
    """Последний утверждённый прайс: категории, затем дерево кнопок до страны и цены."""
    await _present_collected_prices(
        session,
        telegram,
        chat_id,
        namespace=namespace,
        message_id=message_id,
        category_arg=category_arg,
        page=page,
        path=path,
        actor_telegram_id=actor_telegram_id,
    )


def format_draft_lines(items: list[dict[str, Any]]) -> str:
    if not items:
        return "—"
    lines: list[str] = []
    for item in items:
        title = item.get("title") or item.get("sku_key") or "—"
        price = item.get("our_price")
        lines.append(f"{title} — {price} ₽")
    return "\n".join(lines)


def format_review_sources_lines(review: list[dict[str, Any]] | None) -> str:
    """Строка сотруднику: максимальная цена и кто дешевле. Клиенту это не уходит.

    В публичный прайс закупы каналов не попадают — он идёт через
    ``format_published_price_html``.
    """
    if not review:
        return "—"
    lines: list[str] = []
    for row in review:
        title = row.get("title") or row.get("sku_key") or "—"
        line = f"{title} — {format_rub_amount(row.get('our_price') or 0)}"
        notes: list[str] = []
        channel = row.get("channel")
        if channel and row.get("purchase") is not None:
            notes.append(f"{channel}: закуп {format_rub_amount(row['purchase'])}")
        alt = row.get("alt_channel")
        if alt and alt != channel and row.get("alt_purchase") is not None:
            notes.append(
                f"дешевле: {format_rub_amount(row['alt_purchase'])} — {alt}"
            )
        if row.get("markup") is not None:
            notes.append(f"+{format_rub_amount(row['markup'])}")
        if row.get("source") == "regex":
            notes.append("⚠ без LLM")
        if notes:
            line = f"{line} ({'; '.join(notes)})"
        lines.append(line)
    return "\n".join(lines)


PRICE_PUBLISH_KIND = "price_publish"
# Порядок групп публичного прайса = порядок категорий дерева наценок.
_PUBLISH_GROUPS: tuple[tuple[str, str], ...] = tuple(
    (code, label) for _arg, label, code in MARKUP_CATEGORIES
)
_PUBLISH_GROUP_CODES = frozenset(code for code, _label in _PUBLISH_GROUPS)


def price_publish_dedupe_key(draft_id: int, chat_id: int) -> str:
    return f"{PRICE_PUBLISH_KIND}:{draft_id}:{chat_id}"


def _publish_group_code(title: str) -> str:
    """Категория строки прайса — тот же normalizer, что у правил наценок."""
    family = (extract_product_attrs(title).family or "").lower()
    return family if family in _PUBLISH_GROUP_CODES else "other"


def _category_code(arg: int) -> str | None:
    for stored, _label, code in MARKUP_CATEGORIES:
        if stored == arg:
            return code
    return None


def _money(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def collected_client_price(
    item: dict[str, Any],
    review: dict[str, Any] | None,
    rules: list[Any],
    default_markup: Decimal,
) -> Decimal | None:
    """Цена кнопки «Собранные цены»: с наценкой, если в прайсе её ещё нет."""
    our = _money(item.get("our_price"))
    if our is None:
        return None
    purchase = _money((review or {}).get("purchase"))
    if purchase is None:
        purchase = _money(item.get("purchase"))
    stored = _money(review.get("markup")) if review else None
    if (stored is not None and stored > 0) or (purchase is not None and our > purchase):
        return our
    base = purchase if purchase is not None else our
    product = str(item.get("title") or "").strip() or {
        "model": item.get("model"),
        "storage": item.get("storage"),
    }
    markup = get_markup(product, rules, default=default_markup)
    return (base + markup.markup).quantize(Decimal("0.01"))


def client_price_lines_by_category(items: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Клиентская цена по категории. Закуп и поставщик в строку не входят."""
    grouped: dict[str, list[str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("sku_key") or "").strip()
        price = item.get("our_price")
        if not title or price is None:
            continue
        grouped.setdefault(_publish_group_code(title), []).append(
            f"{title} — {format_rub_amount(price)}"
        )
    return grouped


def paginate_collected_lines(
    lines: list[str],
    page: int,
    *,
    limit: int = _COLLECTED_PAGE_CHARS,
) -> tuple[str, int, int]:
    """Текст страницы, её номер и число страниц."""
    pages: list[list[str]] = []
    bucket: list[str] = []
    size = 0
    for line in lines:
        extra = len(line) + (1 if bucket else 0)
        if bucket and size + extra > limit:
            pages.append(bucket)
            bucket = [line]
            size = len(line)
        else:
            bucket.append(line)
            size += extra
    if bucket:
        pages.append(bucket)
    if not pages:
        return "", 0, 1
    index = min(max(page, 0), len(pages) - 1)
    return "\n".join(pages[index]), index, len(pages)


def _collected_callback(
    namespace: str, action: str, arg: int = 0, page: int = 0
) -> CallbackData:
    return CallbackData(namespace=namespace, action=action, arg=arg, page=page)


def collected_price_keyboard(
    namespace: str,
    grouped: dict[str, list[str]],
    *,
    category_arg: int | None = None,
    page: int = 0,
    page_count: int = 1,
) -> dict[str, Any] | None:
    rows: list[list[dict[str, Any]]] = []
    if category_arg is None:
        for stored, label, code in MARKUP_CATEGORIES:
            if not grouped.get(code):
                continue
            rows.append(
                [
                    button(
                        label,
                        cd=_collected_callback(namespace, "price_cat", stored, 0),
                    )
                ]
            )
        return inline_keyboard(rows) if rows else None
    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(
            button(
                "Назад",
                cd=_collected_callback(namespace, "price_cat", category_arg, page - 1),
            )
        )
    if page + 1 < page_count:
        nav.append(
            button(
                "Ещё",
                cd=_collected_callback(namespace, "price_cat", category_arg, page + 1),
            )
        )
    if nav:
        rows.append(nav)
    rows.append(
        [
            button(
                "К категориям",
                cd=_collected_callback(namespace, "collected_prices"),
            )
        ]
    )
    return inline_keyboard(rows)


async def _deliver_collected_view(
    telegram: TelegramClientProtocol,
    chat_id: int,
    text: str,
    markup: dict[str, Any] | None,
    message_id: int | None,
) -> None:
    if message_id is not None:
        try:
            await telegram.edit_message_text(
                chat_id, message_id, text, reply_markup=markup
            )
            return
        except TelegramSendError as exc:
            if "message is not modified" in (exc.description or "").lower():
                return
        except Exception:
            pass
    await telegram.send_message(chat_id, text, reply_markup=markup)


async def _latest_approved_for_browse(
    session: AsyncSession,
) -> tuple[PriceListDraft, bool] | None:
    draft = await session.scalar(
        select(PriceListDraft)
        .where(PriceListDraft.status.in_(_APPROVED_DRAFT_STATUSES))
        .order_by(PriceListDraft.approved_at.desc().nulls_last(), PriceListDraft.id.desc())
        .limit(1)
    )
    if draft is None:
        return None
    return draft, False


async def _present_collected_prices(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    *,
    namespace: str,
    message_id: int | None,
    category_arg: int | None,
    page: int,
    path: str | None = None,
    actor_telegram_id: int | None = None,
) -> None:
    from app.services.catalog_service import load_screen

    step = path if path is not None else (_category_code(category_arg) if category_arg else None)
    screen = await load_screen(
        session,
        mode="browse",
        namespace=namespace,
        path=step,
        page=page,
        actor_telegram_id=actor_telegram_id,
        group_chat_id=None,
    )
    await _deliver_collected_view(
        telegram, chat_id, screen.text, screen.markup, message_id
    )


def format_published_price_html(items: list[dict[str, Any]]) -> str:
    """Публичный прайс для канала: группы по категориям и суммы «47 000 ₽».

    Закуп, наценку и имя поставщика сюда не кладём (test_price_visibility_rules);
    title приходит из текста канала, поэтому экранируется перед parse_mode=HTML.
    """
    grouped: dict[str, list[str]] = {}
    for item in items:
        title = str(item.get("title") or item.get("sku_key") or "").strip()
        price = item.get("our_price")
        if not title or price is None:
            continue
        grouped.setdefault(_publish_group_code(title), []).append(
            f"{sanitize_telegram_html(title)} — {format_rub_amount(price)}"
        )
    blocks = [
        f"<b>{label}</b>\n" + "\n".join(grouped[code])
        for code, label in _PUBLISH_GROUPS
        if grouped.get(code)
    ]
    return "\n\n".join(blocks)


def _publish_date_label(moment: datetime, tz_name: str) -> str:
    """Дата прайса по бизнес-дню (``settings.tz``), а не по UTC."""
    return moment.astimezone(ZoneInfo(tz_name)).strftime("%d.%m.%Y")


async def _enqueue_price_publish(
    session: AsyncSession, *, draft_id: int, chat_id: int, text: str
) -> bool:
    """Одна строка ``telegram_outbox`` на пару (черновик, канал).

    ``dedupe_key`` уникален, поэтому повторное утверждение того же черновика не
    может поставить в очередь второе сообщение.
    """
    inserted = (
        await session.execute(
            insert(TelegramOutbox)
            .values(
                dedupe_key=price_publish_dedupe_key(draft_id, chat_id),
                chat_id=chat_id,
                request_id=None,
                kind=PRICE_PUBLISH_KIND,
                text=text,
                parse_mode=TELEGRAM_HTML_PARSE_MODE,
                status=TelegramOutboxStatus.pending.value,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(TelegramOutbox.id)
        )
    ).scalar_one_or_none()
    return inserted is not None


def _new_product_markup_keyboard(rule_id: int) -> dict[str, Any]:
    return inline_keyboard(
        [
            [
                menu_button(str(preset), "mk_set", rule_id, page=preset)
                for preset in (500, 800, 1000)
            ],
            [menu_button("Своя сумма", "mk_custom", rule_id)],
            [menu_button("Не добавлять", "mk_skip", rule_id)],
        ]
    )


async def notify_unknown_markup_rules(
    telegram: TelegramClientProtocol,
    *,
    chat_ids: list[int],
    rules: list[MarkupRule],
) -> None:
    """Ask owners in bot DM which markup to use for newly parsed products."""
    for rule in rules:
        label = markup_rule_label(rule)
        message = render_template("markup_new_product_prompt", rule_label=label)
        markup = _new_product_markup_keyboard(int(rule.id))
        for chat_id in chat_ids:
            try:
                await telegram.send_message(int(chat_id), message, reply_markup=markup)
            except TelegramSendError as exc:
                logger.warning(
                    "Failed to ask markup for rule_id={} chat_id={}: {}",
                    rule.id,
                    chat_id,
                    exc,
                )


async def _draft_or_alert(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    *,
    result: dict[str, Any],
    stats: IngestStats,
    draft_items: list[dict[str, Any]],
    review_sources: list[dict[str, Any]],
    aggregated_items: int,
    unparsed_raw: int,
    low_confidence: int,
    raw_price_ids: list[int] | tuple[int, ...] | None = None,
    aggregated: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Один финал для крона и ручной кнопки: черновик либо алерт с причиной.

    Пустой прогон обязан оставить причину (no_silent_failure): без черновика
    владелец получает `[ALERT]` с кодом, а не тишину.
    """
    settings = get_settings()
    non_rub_items = await count_non_rub_items(session, raw_price_ids=raw_price_ids)
    if non_rub_items:
        logger.warning("non-RUB parsed items dropped count={}", non_rub_items)
    if not draft_items:
        reasons = diagnose_morning_price(
            stats=stats,
            draft_items=0,
            aggregated_items=aggregated_items,
            llm_configured=bool(llm_configuration_snapshot()["configured"]),
            unparsed_raw=unparsed_raw,
            low_confidence=low_confidence,
            confidence_threshold=settings.confidence_threshold,
            unbound_channels=await count_unbound_price_channels(session),
            stale_channels=await count_stale_bound_channels(session),
            non_rub_items=non_rub_items,
        )
        result["reason"] = [reason.code for reason in reasons]
        if reasons:
            await alert_morning_price(session, telegram, reasons)
        # markup_prompt_rule_ids уже в result: владелец получит вопрос о наценке
        # и без черновика (jobs.run_morning_price читает их отдельно).
        return result

    # Черновик всё равно создаётся, но заметную потерю строк на наценках молча
    # не проходим: оператору уходит алерт о частичной потере.
    drop_reason = diagnose_partial_drop(
        aggregated_items=aggregated_items,
        draft_items=len(draft_items),
        ratio=settings.price_drop_alert_ratio,
    )
    if drop_reason is not None:
        result.setdefault("reason", []).append(drop_reason.code)
        await alert_reasons(
            session, telegram, [drop_reason], template="alert_morning_price_partial"
        )

    existing = await _find_identical_pending_draft(session, draft_items)
    if existing is not None:
        result["draft_id"] = existing.id
        result["reused"] = True
        if existing.status == "stored":
            existing.status = "pending"
        existing.review_sources = review_sources
        needs_approval = existing.status == "pending"
    else:
        from app.services.catalog_service import insert_draft_items, replace_draft_items

        today_approved = await _find_today_approved_draft(session)
        if today_approved is not None:
            today_approved.items = draft_items
            today_approved.review_sources = review_sources
            await session.flush()
            await replace_draft_items(
                session,
                int(today_approved.id),
                aggregated or [],
                draft_items,
            )
            result["draft_id"] = today_approved.id
            result["reused"] = True
            needs_approval = False
            from app.services.approved_price_list_cache import (
                invalidate_approved_price_list_cache,
            )

            invalidate_approved_price_list_cache()
        else:
            draft = PriceListDraft(
                items=draft_items, review_sources=review_sources, status="pending"
            )
            session.add(draft)
            await session.flush()
            await insert_draft_items(
                session, int(draft.id), aggregated or [], draft_items
            )
            result["draft_id"] = draft.id
            result["reused"] = False
            needs_approval = True
    draft_id = result.get("draft_id")
    outcome: str | None = None
    if draft_id is not None:
        await supersede_other_pending_drafts(session, keep_id=int(draft_id))
        if needs_approval:
            outcome = await approve_price_draft(
                session,
                draft_id=int(draft_id),
                employee_id=None,
                telegram=telegram,
            )
            if outcome == "delivery_unavailable":
                await session.execute(
                    text(
                        """
                        UPDATE price_list_drafts
                        SET status = 'approved',
                            approved_at = :approved_at
                        WHERE id = :draft_id AND status = 'pending'
                        """
                    ),
                    {
                        "draft_id": int(draft_id),
                        "approved_at": datetime.now(UTC),
                    },
                )
            current = await session.get(PriceListDraft, int(draft_id))
            if current is not None:
                await session.refresh(current)
    result["approve_outcome"] = outcome
    result["notify_draft"] = False
    return result


async def _project_channel_prices(
    session: AsyncSession, aggregated: list[dict[str, Any]]
) -> None:
    """Снимок цен каналов в канонических ключах — источник оффера по заявке.

    Флаг выключен → ничего не происходит. Сбой проекции не отменяет черновик:
    savepoint откатывает только её, причина остаётся в логах.
    """
    if not get_settings().channel_sku_price_projection_enabled:
        return
    from app.services.channel_sku_price_service import rebuild_channel_sku_prices

    try:
        async with session.begin_nested():
            await rebuild_channel_sku_prices(session, aggregated, invalidate_missing=True)
    except Exception:
        logger.exception("channel_sku_price_projection_failed")


async def rebuild_today_draft(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
) -> dict[str, Any]:
    """Пересобрать черновик из уже разобранных цен. Каналы заново не качает."""
    settings = get_settings()
    aggregated = await aggregate_today(session)
    rules = await load_rules(session)
    draft_items = build_draft_items(aggregated, rules, settings.default_markup)
    await _project_channel_prices(session, aggregated)
    result: dict[str, Any] = {
        "status": "ok",
        "draft_id": None,
        "items": len(draft_items),
        "raw_prices_new": 0,
        "degraded": 0,
        "markup_prompt_rule_ids": [],
        "notify_draft": False,
    }
    return await _draft_or_alert(
        session,
        telegram,
        result=result,
        stats=IngestStats(raw_new=0, degraded=0, channels_checked=1, posts_seen=len(aggregated)),
        draft_items=draft_items,
        review_sources=build_review_sources(aggregated, draft_items),
        aggregated_items=len(aggregated),
        unparsed_raw=await count_unparsed_raw_prices_today(session),
        low_confidence=await count_low_confidence_items_today(session),
        aggregated=aggregated,
    )


def _draft_notified_key(draft_id: int) -> str:
    return f"price_draft_notified:{draft_id}"


async def report_parse_fallback(
    session: AsyncSession,
    parse_stats: ParseStats,
) -> None:
    """Счётчики «в тексте цены есть, LLM молчит». В чат это не пишем."""
    if not parse_stats.llm_empty_with_tokens:
        return
    await record_price_sanity_counters(session, parse_stats)


async def remind_unapproved_price_draft(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    *,
    draft_id: int | None = None,
) -> bool:
    """Один раз сообщить, что черновик прайса ещё не утверждён."""
    from app.services import app_settings_service

    if draft_id is None:
        draft_id = await session.scalar(
            select(PriceListDraft.id)
            .where(PriceListDraft.status == "pending")
            .order_by(PriceListDraft.id.desc())
            .limit(1)
        )
    if draft_id is None:
        return False
    key = _draft_notified_key(int(draft_id))
    if await app_settings_service.get_setting(session, key) is not None:
        return False
    approval_chats = await resolve_price_draft_destinations(session)
    if not approval_chats:
        return False
    message = render_template("price_draft_pending", draft_id=int(draft_id))
    markup = _price_draft_keyboard(int(draft_id))
    sent = 0
    for chat_id in approval_chats:
        try:
            await telegram.send_message(int(chat_id), message, reply_markup=markup)
            sent += 1
        except TelegramSendError as exc:
            logger.warning(
                "Failed to remind pending draft_id={} chat_id={}: {}",
                draft_id,
                chat_id,
                exc,
            )
    if sent == 0:
        return False
    await app_settings_service.set_setting(session, key, datetime.now(UTC).isoformat())
    await session.flush()
    return True


async def repair_parsed_item_sim_from_raw(
    session: AsyncSession,
    *,
    raw_price_ids: list[int] | tuple[int, ...] | None = None,
) -> int:
    """Подставить SIM из строки сырья в уже разобранные позиции."""
    stmt = (
        select(ParsedItem)
        .join(RawPrice, RawPrice.id == ParsedItem.raw_price_id)
        .options(selectinload(ParsedItem.raw_price))
    )
    if raw_price_ids is not None and raw_price_ids:
        stmt = stmt.where(RawPrice.id.in_(tuple(raw_price_ids)))
    else:
        stmt = stmt.where(RawPrice.received_at >= _today_start_utc(get_settings().tz))
    rows = list((await session.execute(stmt)).scalars().all())
    updated = 0
    for row in rows:
        raw = row.raw_price
        text_body = (raw.text or "").strip() if raw is not None else ""
        if not text_body:
            continue
        new_sim = sim_for_materialized_line(text_body, row.price, row.sim)
        model, storage = canonicalize_catalog_fields(row.model, row.storage)
        new_key = canonical_sku_key(
            model=model,
            storage=storage,
            color=row.color,
            region=row.region,
            sim=new_sim,
            strict=True,
        )
        if new_sim == row.sim and new_key == row.sku_key:
            continue
        row.sim = new_sim
        row.sku_key = new_key
        updated += 1
    if updated:
        await session.flush()
    return updated


async def build_morning_price(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
) -> dict[str, Any]:
    """Ingest channel prices, parse, and queue a pending draft for owner approval."""
    settings = get_settings()
    stats = await ingest_channel_prices(session)
    parse_stats = await parse_pending_raw_prices(session)
    await report_parse_fallback(session, parse_stats)
    await repair_parsed_item_sim_from_raw(session)
    aggregated = await aggregate_today(session)
    rules = await load_rules(session)
    unknown_rules = await collect_unknown_markup_products(session, aggregated, rules)
    rules = await load_rules(session)
    draft_items = build_draft_items(aggregated, rules, settings.default_markup)
    await _project_channel_prices(session, aggregated)

    result: dict[str, Any] = {
        "status": "ok",
        "draft_id": None,
        "items": len(draft_items),
        "raw_prices_new": stats.raw_new,
        "degraded": stats.degraded,
        "markup_prompt_rule_ids": [int(rule.id) for rule in unknown_rules],
        "notify_draft": False,
    }
    return await _draft_or_alert(
        session,
        telegram,
        result=result,
        stats=stats,
        draft_items=draft_items,
        review_sources=build_review_sources(aggregated, draft_items),
        aggregated_items=len(aggregated),
        unparsed_raw=await count_unparsed_raw_prices_today(session),
        low_confidence=await count_low_confidence_items_today(session),
        aggregated=aggregated,
    )


async def build_full_history_price(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
) -> dict[str, Any]:
    """Ручная кнопка: последние N постов каждого канала, максимальная цена по sku и наценка.

    Побеждает максимальный закуп; внутри канала пост уже склеен в один
    raw_price, поэтому старая цена не перекрывает исправленную.
    ``our_price`` в черновике — закуп плюс наценка. «Собранные цены» и новый
    запрос в чате заказчика читают именно это поле после утверждения.
    """
    settings = get_settings()
    ingest = await ingest_latest_channel_prices(session, latest=MANUAL_PRICE_LATEST_POSTS)
    stats = ingest.stats
    parse_stats = await parse_raw_prices_for_ids(session, ingest.raw_price_ids)
    await report_parse_fallback(session, parse_stats)
    await repair_parsed_item_sim_from_raw(session, raw_price_ids=ingest.raw_price_ids)
    aggregated = await aggregate_from_raw_price_ids(
        session,
        ingest.raw_price_ids,
        mode="highest",
    )
    rules = await load_rules(session)
    unknown_rules = await collect_unknown_markup_products(session, aggregated, rules)
    rules = await load_rules(session)
    draft_items = build_draft_items(aggregated, rules, settings.default_markup)
    review_sources = build_review_sources(aggregated, draft_items)
    await _project_channel_prices(session, aggregated)

    result: dict[str, Any] = {
        "status": "ok",
        "draft_id": None,
        "items": len(draft_items),
        "raw_prices_new": stats.raw_new,
        "degraded": stats.degraded,
        "markup_prompt_rule_ids": [int(rule.id) for rule in unknown_rules],
        "notify_draft": False,
    }
    return await _draft_or_alert(
        session,
        telegram,
        result=result,
        stats=stats,
        draft_items=draft_items,
        review_sources=review_sources,
        aggregated_items=len(aggregated),
        unparsed_raw=await count_unparsed_raw_prices_all(session),
        low_confidence=await count_low_confidence_items_all(session),
        raw_price_ids=ingest.raw_price_ids,
        aggregated=aggregated,
    )


async def supersede_other_pending_drafts(
    session: AsyncSession, *, keep_id: int
) -> int:
    """Закрыть прочие pending без публикации. Текущий черновик не трогаем."""
    result = await session.execute(
        update(PriceListDraft)
        .where(PriceListDraft.status == "pending", PriceListDraft.id != keep_id)
        .values(status="superseded")
    )
    return int(result.rowcount or 0)


async def notify_morning_price_draft(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    *,
    draft_id: int,
) -> None:
    """Одно сообщение на утверждение: дельта к последнему утверждённому прайсу."""
    approval_chats = await resolve_price_draft_destinations(session)
    if not approval_chats:
        logger.warning(
            "No PRICE_APPROVAL_CHAT_IDS / PRICE_APPROVAL_CHAT_ID / ADMIN_ALERT_CHAT_ID "
            "and no owners with dm_ok; draft {} not sent",
            draft_id,
        )
        return
    draft = await session.get(PriceListDraft, draft_id)
    items_block = await draft_change_block(session, draft) if draft is not None else "—"
    message = render_template(
        "price_draft",
        draft_id=draft_id,
        items_block=items_block,
    )
    markup = _price_draft_keyboard(draft_id)
    sent = 0
    for chat_id in approval_chats:
        try:
            await telegram.send_message(int(chat_id), message, reply_markup=markup)
            sent += 1
        except TelegramSendError as exc:
            logger.warning(
                "Failed to notify approval chat_id={} for draft_id={}: {}",
                chat_id,
                draft_id,
                exc,
            )
    if sent:
        from app.services import app_settings_service

        await app_settings_service.set_setting(
            session, _draft_notified_key(draft_id), datetime.now(UTC).isoformat()
        )
        await session.flush()


async def approve_price_draft(
    session: AsyncSession,
    *,
    draft_id: int,
    employee_id: int | None,
    telegram: TelegramClientProtocol,
    approver_telegram_id: int | None = None,
) -> str:
    """
    Atomically approve pending draft and publish to configured channels.

    Channels come from the ``price_publish_channels`` registry (env seeded as
    fallback). Returns ``approved`` | ``approved_partial`` | ``approved_queued``
    | ``not_found`` | ``already_processed`` | ``delivery_unavailable``.
    """
    now = datetime.now(UTC)
    settings = get_settings()
    if settings.price_publish_via_outbox and not settings.client_price_inline_delivery:
        from app.services.heartbeat_service import (
            heartbeat_is_fresh,
            latest_heartbeat_at,
        )

        if not heartbeat_is_fresh(await latest_heartbeat_at(session, "worker")):
            return "delivery_unavailable"
    result = await session.execute(
        text(
            """
            UPDATE price_list_drafts
            SET status = 'approved',
                approved_by = :employee_id,
                approved_by_telegram_id = :approver_telegram_id,
                approved_at = :approved_at
            WHERE id = :draft_id AND status = 'pending'
            RETURNING id, items
            """
        ),
        {
            "draft_id": draft_id,
            "employee_id": employee_id,
            "approver_telegram_id": approver_telegram_id,
            "approved_at": now,
        },
    )
    row = result.mappings().first()
    if row is None:
        existing = await session.get(PriceListDraft, draft_id)
        if existing is None:
            return "not_found"
        return "already_processed"

    items = row["items"] if isinstance(row["items"], list) else []
    settings = get_settings()
    publish_text = render_template(
        "price_list_published_html",
        date=_publish_date_label(now, settings.tz),
        groups_block=format_published_price_html(items),
    )
    targets = await resolve_publish_targets(session)
    if not targets:
        logger.warning("approved draft_id={} has no publish channels", draft_id)
        from app.services.alert_service import notify_operators

        await notify_operators(
            session,
            f"⚠️ Прайс #{draft_id} утверждён, но каналов публикации нет.\n"
            "Добавьте их в меню «Публикация прайса».",
            telegram=telegram,
        )
    if settings.price_publish_via_outbox:
        # Доставка — за worker'ом: сбой уходит в ретрай/DLQ, а не теряется
        # в момент нажатия (история OPS-008).
        queued = 0
        for chat_id in targets:
            if await _enqueue_price_publish(
                session, draft_id=draft_id, chat_id=int(chat_id), text=publish_text
            ):
                queued += 1
        outcome = "approved_queued" if queued else "approved"
    else:
        failed = 0
        for chat_id in targets:
            try:
                from app.services.parser_client import (
                    ParserClientError,
                    send_price_as_userbot,
                )

                await send_price_as_userbot(
                    int(chat_id),
                    publish_text,
                    dedupe_key=price_publish_dedupe_key(draft_id, int(chat_id)),
                )
            except ParserClientError as exc:
                logger.warning(
                    "Failed to publish approved draft_id={} chat_id={}: {}",
                    draft_id,
                    chat_id,
                    exc,
                )
                failed += 1
        outcome = "approved_partial" if failed else "approved"
    await record_audit(
        session,
        action="price_draft_approve",
        entity_type="price_list_draft",
        entity_id=str(draft_id),
        actor_telegram_id=approver_telegram_id,
        new_state={
            "status": outcome,
            "channels": len(targets),
            "via_outbox": settings.price_publish_via_outbox,
        },
    )
    if outcome in _PUBLISHED_OUTCOMES:
        from app.services.approved_price_list_cache import (
            invalidate_approved_price_list_cache,
        )
        from app.services.first_price_publication_service import (
            replay_unresolved_price_list_requests,
        )

        invalidate_approved_price_list_cache()
        await replay_unresolved_price_list_requests(session, telegram)
    return outcome


class LatestApproval(NamedTuple):
    outcome: str
    draft_id: int | None


async def approve_latest_pending_draft(
    session: AsyncSession,
    *,
    employee_id: int | None,
    telegram: TelegramClientProtocol,
    approver_telegram_id: int | None = None,
) -> LatestApproval:
    """Утвердить самый новый pending и только потом закрыть остальные без поста."""
    latest_id = await session.scalar(
        select(PriceListDraft.id)
        .where(PriceListDraft.status == "pending")
        .order_by(PriceListDraft.id.desc())
        .limit(1)
    )
    if latest_id is None:
        return LatestApproval("not_found", None)
    outcome = await approve_price_draft(
        session,
        draft_id=int(latest_id),
        employee_id=employee_id,
        telegram=telegram,
        approver_telegram_id=approver_telegram_id,
    )
    if outcome in _PUBLISHED_OUTCOMES:
        await supersede_other_pending_drafts(session, keep_id=int(latest_id))
    return LatestApproval(outcome, int(latest_id))


async def reject_price_draft(
    session: AsyncSession,
    *,
    draft_id: int,
    employee_id: int | None,
    approver_telegram_id: int | None = None,
) -> str:
    """Atomically reject pending draft. Returns outcome key."""
    now = datetime.now(UTC)
    result = await session.execute(
        text(
            """
            UPDATE price_list_drafts
            SET status = 'rejected',
                approved_by = :employee_id,
                approved_by_telegram_id = :approver_telegram_id,
                approved_at = :approved_at
            WHERE id = :draft_id AND status = 'pending'
            RETURNING id
            """
        ),
        {
            "draft_id": draft_id,
            "employee_id": employee_id,
            "approver_telegram_id": approver_telegram_id,
            "approved_at": now,
        },
    )
    row = result.first()
    if row is None:
        existing = await session.get(PriceListDraft, draft_id)
        if existing is None:
            return "not_found"
        return "already_processed"
    await record_audit(
        session,
        action="price_draft_reject",
        entity_type="price_list_draft",
        entity_id=str(draft_id),
        actor_telegram_id=approver_telegram_id,
        new_state={"status": "rejected"},
    )
    return "rejected"
