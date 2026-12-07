"""Периодическая синхронизация прайс-каналов и дайджест изменений (план 2a).

Синхронизация тянет посты каналов, разбирает их и сравнивает собранные
минимальные цены с последним утверждённым прайсом. Черновик сам не создаёт —
владелец получает один дайджест за день с кнопкой «Обновить прайс».
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import AppSetting, PriceListDraft
from app.services.parser_diagnostics import Reason, alert_morning_price
from app.services.price_service import (
    aggregate_today,
    build_draft_items,
    ingest_channel_prices,
    load_rules,
    parse_pending_raw_prices,
    remind_unapproved_price_draft,
    report_parse_fallback,
    resolve_price_draft_destinations,
)
from app.telegram.client import TelegramClientProtocol, TelegramSendError
from app.templates.messages_ru import render_template

_DIGEST_PREFIX = "price_digest:"
_APPROVED_STATUSES = ("approved", "approved_partial", "approved_queued")


def price_fingerprint(items: list[dict[str, Any]] | None) -> str:
    """Отпечаток набора (SKU, цена клиента); порядок строк не важен."""
    rows = sorted(
        (str(item.get("sku_key") or ""), str(item.get("our_price") or ""))
        for item in (items or [])
        if isinstance(item, dict)
    )
    payload = "\n".join(f"{sku}:{price}" for sku, price in rows)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def price_diff_lines(
    draft_items: list[dict[str, Any]],
    approved_items: list[dict[str, Any]] | None,
) -> list[str]:
    """Строки дайджеста: новая позиция или изменение цены против прайса."""
    approved = {
        str(item.get("sku_key") or ""): str(item.get("our_price") or "")
        for item in (approved_items or [])
        if isinstance(item, dict)
    }
    lines: list[str] = []
    for item in draft_items:
        if not isinstance(item, dict):
            continue
        sku = str(item.get("sku_key") or "")
        price = str(item.get("our_price") or "")
        title = str(item.get("title") or sku or "—")
        old = approved.get(sku) if approved else None
        if old is None:
            change = "новая позиция" if approved else "нет утверждённого прайса"
        elif old != price:
            change = f"было {old}"
        else:
            continue
        lines.append(
            render_template("price_changed_digest_line", title=title, price=price, change=change)
        )
    return lines


async def _latest_approved_items(session: AsyncSession) -> list[dict[str, Any]] | None:
    """items последнего утверждённого прайса; None, если прайса не было."""
    draft = await session.scalar(
        select(PriceListDraft)
        .where(PriceListDraft.status.in_(_APPROVED_STATUSES))
        .order_by(PriceListDraft.approved_at.desc().nulls_last(), PriceListDraft.id.desc())
        .limit(1)
    )
    if draft is None or not isinstance(draft.items, list):
        return None
    return draft.items


async def send_price_changed_digest(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    *,
    draft_items: list[dict[str, Any]],
    approved_items: list[dict[str, Any]] | None,
) -> bool:
    """Один дайджест за день на отпечаток набора. False — уже отправляли."""
    fingerprint = price_fingerprint(draft_items)
    today = datetime.now(UTC).date().isoformat()
    dedupe_key = f"{_DIGEST_PREFIX}{today}:{fingerprint}"
    if await session.get(AppSetting, dedupe_key) is not None:
        return False

    lines = price_diff_lines(draft_items, approved_items)
    text = render_template(
        "price_changed_digest",
        date=today,
        lines_block="\n".join(lines) or "—",
    )
    destinations = await resolve_price_draft_destinations(session)
    sent = 0
    for chat_id in destinations:
        try:
            await telegram.send_message(int(chat_id), text, reply_markup=_rebuild_keyboard())
            sent += 1
        except TelegramSendError as exc:
            logger.warning("price digest send failed chat_id={}: {}", chat_id, exc)
    if sent == 0:
        return False
    from app.services import app_settings_service

    await app_settings_service.set_setting(session, dedupe_key, datetime.now(UTC).isoformat())
    await session.flush()
    return True


def _rebuild_keyboard() -> dict[str, Any]:
    from app.telegram.keyboards import CallbackData, button, inline_keyboard

    return inline_keyboard(
        [[button("Обновить прайс", cd=CallbackData(namespace="price", action="rebuild", arg=0))]]
    )


async def run_price_sync(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
) -> dict[str, Any]:
    """Синхронизация каналов: забрать, разобрать, сравнить с утверждённым прайсом."""
    settings = get_settings()
    if settings.price_sync_interval_minutes <= 0:
        return {"status": "skipped", "reason": "sync_disabled"}

    stats = await ingest_channel_prices(session)
    parse_stats = await parse_pending_raw_prices(session)
    await report_parse_fallback(session, parse_stats)
    await remind_unapproved_price_draft(session, telegram)
    aggregated = await aggregate_today(session)
    rules = await load_rules(session)
    draft_items = build_draft_items(aggregated, rules, settings.default_markup)

    if stats.faults and not draft_items:
        # Данных нет из-за парсера — причина обязана дойти до оператора.
        reasons = [Reason(f"parser_{code}", code) for code in dict.fromkeys(stats.faults)]
        await alert_morning_price(session, telegram, reasons)

    approved_items = await _latest_approved_items(session)
    if not draft_items:
        return {
            "status": "ok",
            "changed": False,
            "items": 0,
            "raw_new": stats.raw_new,
            "degraded": stats.degraded,
        }

    if approved_items is not None and price_fingerprint(draft_items) == price_fingerprint(approved_items):
        return {
            "status": "ok",
            "changed": False,
            "items": len(draft_items),
            "raw_new": stats.raw_new,
            "degraded": stats.degraded,
        }

    sent = await send_price_changed_digest(
        session,
        telegram,
        draft_items=draft_items,
        approved_items=approved_items,
    )
    return {
        "status": "ok",
        "changed": True,
        "digest_sent": sent,
        "items": len(draft_items),
        "raw_new": stats.raw_new,
        "degraded": stats.degraded,
    }
