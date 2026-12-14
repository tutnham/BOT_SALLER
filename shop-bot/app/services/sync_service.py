"""Проекция последнего утверждённого прайса в shop_products.

Повтор того же черновика переписывает цены, только если изменился хеш строк. Запрос фото идёт отдельно и не чаще раза в сутки
на позицию.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Protocol

from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ShopProduct, ShopSyncState
from app.services.photos import (
    category_keyboard,
    fill_shared_photo_gaps,
    image_map,
    needs_photo_request,
    variant_colors,
)
from app.services.projection import ProductDraft, group_rows, rows_from_records

_DRAFT_SQL = text(
    """
    SELECT id, approved_at
    FROM price_list_drafts
    WHERE status = 'approved'
    ORDER BY CASE WHEN approved_at IS NULL THEN 1 ELSE 0 END, approved_at DESC, id DESC
    LIMIT 1
    """
)
_ITEMS_SQL = text(
    """
    SELECT brand, family, generation, variant, storage, color, region, sim, title, price, sku_key
    FROM price_list_items
    WHERE draft_id = :draft_id
    """
)


class MessageSink(Protocol):
    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict | None = None,
    ) -> int: ...

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict | None = None,
    ) -> None: ...


def _row_hash(draft: ProductDraft) -> str:
    payload = json.dumps(
        {
            "product_key": draft.product_key,
            "family": draft.family,
            "generation": draft.generation,
            "variant": draft.variant,
            "storage": draft.storage,
            "title": draft.title,
            "price_min": format(draft.price_min, "f"),
            "sku_keys": draft.sku_keys,
            "variants": [variant.as_dict() for variant in draft.variants],
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def catalog_hash(drafts: list[ProductDraft]) -> str:
    parts: list[str] = []
    for draft in sorted(drafts, key=lambda item: item.product_key):
        for variant in sorted(draft.variants, key=lambda item: item.sku_key):
            supplier = "" if variant.supplier_id is None else str(variant.supplier_id)
            parts.append(
                f"{draft.product_key}|{variant.sku_key}|{format(variant.price, 'f')}|{supplier}|{variant.supplier_name}"
            )
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


async def load_latest_approved(session: AsyncSession) -> tuple[int, list[ProductDraft]] | None:
    row = (await session.execute(_DRAFT_SQL)).mappings().first()
    if row is None:
        return None
    draft_id = int(row["id"])
    result = await session.execute(_ITEMS_SQL, {"draft_id": draft_id})
    records = [dict(row) for row in result.mappings().all()]
    source_row = (
        await session.execute(
            text("SELECT review_sources FROM price_list_drafts WHERE id = :draft_id"),
            {"draft_id": int(draft_id)},
        )
    ).scalar_one_or_none()
    return draft_id, group_rows(rows_from_records(records, _sources_by_sku(source_row)))


def _sources_by_sku(raw: object) -> dict[str, tuple[int | None, str]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    if not isinstance(raw, list):
        return {}
    sources: dict[str, tuple[int | None, str]] = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        sku = str(row.get("sku_key") or "").strip()
        if not sku:
            continue
        supplier_raw = row.get("supplier_id")
        supplier_id = supplier_raw if isinstance(supplier_raw, int) and not isinstance(supplier_raw, bool) else None
        if supplier_id is None and isinstance(supplier_raw, str) and supplier_raw.strip().isdigit():
            supplier_id = int(supplier_raw.strip())
        sources[sku] = (supplier_id, str(row.get("channel") or "").strip())
    return sources


async def _state(session: AsyncSession) -> ShopSyncState:
    state = await session.get(ShopSyncState, 1)
    if state is None:
        state = ShopSyncState(id=1)
        session.add(state)
        await session.flush()
    return state


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _photo_inheritance_index(
    rows: list[ShopProduct],
) -> dict[tuple[str, str, str], dict[str, str]]:
    index: dict[tuple[str, str, str], dict[str, str]] = {}
    for row in rows:
        if str(row.product_key).startswith("manual:"):
            continue
        key = (row.family or "", row.generation or "", row.variant or "")
        bucket = index.setdefault(key, {})
        for color, file_id in image_map(row).items():
            bucket.setdefault(color, file_id)
    return index


async def apply_draft(session: AsyncSession, drafts: list[ProductDraft]) -> None:
    from sqlalchemy import select

    rows = list((await session.scalars(select(ShopProduct))).all())
    by_key = {row.product_key: row for row in rows}
    inherit_photos = _photo_inheritance_index(rows)
    incoming = {draft.product_key for draft in drafts}
    now = datetime.now(UTC)
    for draft in drafts:
        digest = _row_hash(draft)
        row = by_key.get(draft.product_key)
        if row is not None and row.row_hash == digest and row.active:
            continue
        if row is None:
            row = ShopProduct(
                product_key=draft.product_key,
                price_min=draft.price_min,
                sku_keys=[],
                variants=[],
                color_images={},
            )
            session.add(row)
            by_key[draft.product_key] = row
        row.family = draft.family
        row.generation = draft.generation
        row.variant = draft.variant
        row.storage = draft.storage
        row.title = draft.title
        row.price_min = draft.price_min
        row.sku_keys = list(draft.sku_keys)
        row.variants = [item.as_dict() for item in draft.variants]
        kept = dict(image_map(row))
        for color, file_id in inherit_photos.get(
            (draft.family, draft.generation, draft.variant), {}
        ).items():
            kept.setdefault(color, file_id)
        colors_now = {item.color for item in draft.variants}
        row.color_images = {color: file_id for color, file_id in kept.items() if color in colors_now}
        row.image_file_id = next(iter(row.color_images.values()), None)
        row.row_hash = digest
        row.active = True
        row.published = bool(row.color_images)
        row.updated_at = now
    for row in rows:
        if str(row.product_key).startswith("manual:"):
            continue
        if row.product_key not in incoming:
            row.active = False
            row.published = False
            row.updated_at = now
    fill_shared_photo_gaps([row for row in by_key.values() if row.active])
    await session.flush()


def _active_rows(rows: list[ShopProduct]) -> list[ShopProduct]:
    return sorted(rows, key=lambda row: (row.title, row.id))


async def photographed_products(session: AsyncSession) -> list[ShopProduct]:
    from sqlalchemy import select

    rows = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.active.is_(True)))).all()
    )
    return [row for row in _active_rows(rows) if image_map(row)]


async def missing_photo_products(session: AsyncSession) -> list[ShopProduct]:
    from sqlalchemy import select

    rows = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.active.is_(True)))).all()
    )
    ready = []
    for row in _active_rows(rows):
        images = image_map(row)
        colors = variant_colors(row.variants) or [""]
        if any(not images.get(color) for color in colors):
            ready.append(row)
    return ready


async def notify_missing_photos(
    session: AsyncSession,
    telegram: MessageSink,
    *,
    owners_chat_id: int | None,
    now: datetime,
    cooldown: timedelta,
) -> int:
    if not owners_chat_id:
        return 0
    rows = await missing_photo_products(session)
    due = [
        row
        for row in rows
        if needs_photo_request(
            active=row.active,
            image_file_id=None,
            image_requested_at=_as_utc(row.image_requested_at),
            now=now,
            cooldown=cooldown,
        )
    ]
    if not due:
        return 0
    text_value, markup = category_keyboard([row.family for row in rows])
    state = await _state(session)
    message_id = state.photo_message_id
    if message_id:
        try:
            await telegram.edit_message_text(
                owners_chat_id, int(message_id), text_value, reply_markup=markup
            )
        except Exception:
            logger.warning("photo list edit failed, sending a new message")
            message_id = await telegram.send_message(
                owners_chat_id, text_value, reply_markup=markup
            )
            state.photo_message_id = message_id
    else:
        state.photo_message_id = await telegram.send_message(
            owners_chat_id, text_value, reply_markup=markup
        )
    for row in due:
        row.image_requested_at = now
    state.updated_at = now
    await session.flush()
    return len(due)


async def sync_catalog(
    session: AsyncSession,
    telegram: MessageSink,
    *,
    owners_chat_id: int | None,
    now: datetime | None = None,
    cooldown: timedelta | None = None,
) -> dict[str, int | None]:
    moment = now or datetime.now(UTC)
    state = await _state(session)
    head = (await session.execute(_DRAFT_SQL)).mappings().first()
    draft_id: int | None = int(head["id"]) if head is not None else None
    applied = 0
    if (
        draft_id is not None
        and state.last_draft_id == draft_id
        and state.last_price_hash
    ):
        requested = await notify_missing_photos(
            session,
            telegram,
            owners_chat_id=owners_chat_id,
            now=moment,
            cooldown=cooldown or timedelta(hours=24),
        )
        await session.commit()
        return {"draft_id": draft_id, "applied": 0, "photo_requests": requested}
    loaded = await load_latest_approved(session)
    if loaded is not None:
        draft_id, drafts = loaded
        digest = catalog_hash(drafts)
        if state.last_draft_id != draft_id or state.last_price_hash != digest:
            await apply_draft(session, drafts)
            state.last_draft_id = draft_id
            state.last_price_hash = digest
            state.updated_at = moment
            applied = len(drafts)
    requested = await notify_missing_photos(
        session,
        telegram,
        owners_chat_id=owners_chat_id,
        now=moment,
        cooldown=cooldown or timedelta(hours=24),
    )
    await session.commit()
    return {"draft_id": draft_id, "applied": applied, "photo_requests": requested}
