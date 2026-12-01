"""Клик по кнопке их бота. Исполняет только парсер, и только после нажатия человека."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import AppSetting, SupplierBotButtonRef, SupplierBotCollectRequest
from app.services.audit_service import record_admin_mutation
from app.services.daily_sku_price_service import business_date_only

CLICKS_BANNED_KEY = "supplier_bot_clicks_banned"
_LETTERS = "A-Za-zА-Яа-яЁё"
_DENY_WORDS = (
    "заказать",
    "оформить",
    "оплатить",
    "резерв",
    "корзина",
    "отмена",
    "settings",
)
_DENY = re.compile(
    "(?<![" + _LETTERS + "])(?:" + "|".join(re.escape(word) for word in _DENY_WORDS) + ")"
)


@dataclass(frozen=True)
class ClickDecision:
    status: str
    detail: str
    collect_id: UUID | None = None
    created: bool = False


def button_hash(message_id: int, callback_data: str) -> int:
    digest = hashlib.sha256(f"{message_id}:{callback_data}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def callback_hash(callback_data: str) -> str:
    return hashlib.sha256(callback_data.encode()).hexdigest()


def denied_reason(text: str, *, kind: str) -> str | None:
    if kind != "callback":
        return "bot_click_denied"
    if _DENY.search(text.casefold()):
        return "bot_click_denied"
    return None


async def clicks_banned(session: AsyncSession) -> bool:
    row = await session.get(AppSetting, CLICKS_BANNED_KEY)
    return row is not None and row.value == "true"


async def set_clicks_banned(
    session: AsyncSession,
    *,
    banned: bool,
    actor_telegram_id: int | None,
) -> None:
    row = await session.get(AppSetting, CLICKS_BANNED_KEY)
    if row is None:
        session.add(AppSetting(key=CLICKS_BANNED_KEY, value="true" if banned else "false"))
    else:
        row.value = "true" if banned else "false"
    await record_admin_mutation(
        session,
        action="supplier_bot_clicks_ban" if banned else "supplier_bot_clicks_allow",
        entity_type="supplier_bot",
        entity_id="clicks",
        actor_telegram_id=actor_telegram_id,
        new_state={"banned": banned},
    )
    await session.flush()


async def remember_button(
    session: AsyncSession,
    *,
    source_ref_id: int,
    message_id: int,
    callback_data: str,
    button_text: str,
    business_date: date,
) -> SupplierBotButtonRef | None:
    hashed = button_hash(message_id, callback_data)
    existing = await session.scalar(
        select(SupplierBotButtonRef).where(
            SupplierBotButtonRef.source_ref_id == source_ref_id,
            SupplierBotButtonRef.button_hash == hashed,
            SupplierBotButtonRef.business_date == business_date,
        )
    )
    if existing is None:
        row = SupplierBotButtonRef(
            source_ref_id=source_ref_id,
            button_hash=hashed,
            message_id=message_id,
            callback_data=callback_data,
            button_text=button_text,
            business_date=business_date,
        )
        session.add(row)
        await session.flush()
        return row
    if existing.callback_data != callback_data:
        return None
    return existing


async def prepare_click(
    session: AsyncSession,
    *,
    source_key: str,
    message_id: int,
    callback_data: str,
    button_text: str,
    kind: str,
    allowlist: list[str],
    enabled: bool,
    consent_ref: str | None,
    operator_telegram_id: int | None,
) -> ClickDecision:
    """Решение до HTTP. Повтор того же id второй POST не планирует."""
    settings = get_settings()
    if not settings.supplier_bot_clicks_enabled:
        return ClickDecision("denied", "нет транспорта")
    if await clicks_banned(session):
        return ClickDecision("denied", "bot_click_denied")
    if not enabled or not (consent_ref or "").strip():
        return ClickDecision("denied", "bot_disabled_without_consent")
    if not allowlist or callback_data not in allowlist:
        return ClickDecision("denied", "bot_click_denied")
    if denied_reason(button_text, kind=kind):
        return ClickDecision("denied", "bot_click_denied")

    day = business_date_only()
    hashed = callback_hash(callback_data)
    existing = await session.scalar(
        select(SupplierBotCollectRequest).where(
            SupplierBotCollectRequest.source_key == source_key,
            SupplierBotCollectRequest.message_id == message_id,
            SupplierBotCollectRequest.callback_data_hash == hashed,
            SupplierBotCollectRequest.business_date == day,
        )
    )
    if existing is not None:
        detail = (
            "клик не повторяем"
            if existing.status == "unknown"
            else existing.status
        )
        return ClickDecision(existing.status, detail, collect_id=existing.id, created=False)

    collect_id = uuid4()
    session.add(
        SupplierBotCollectRequest(
            id=collect_id,
            source_key=source_key,
            message_id=message_id,
            callback_data_hash=hashed,
            business_date=day,
            status="pending",
            operator_telegram_id=operator_telegram_id,
        )
    )
    await record_admin_mutation(
        session,
        action="supplier_bot_click",
        entity_type="supplier_bot_collect",
        entity_id=str(collect_id),
        actor_telegram_id=operator_telegram_id,
        new_state={"source_key": source_key, "message_id": message_id},
    )
    await session.flush()
    return ClickDecision("pending", "started", collect_id=collect_id, created=True)


async def execute_collect(
    session: AsyncSession,
    collect_id: UUID,
    *,
    quiet_seconds: int,
) -> dict[str, Any]:
    """Один POST на новый pending. Повтор этого id только читает состояние."""
    from app.services import parser_client
    from app.services.price_service import rebuild_today_draft
    from app.services.supplier_bot_ingest import ingest_bot_price
    from app.telegram.client import get_telegram_client

    row = await session.get(SupplierBotCollectRequest, collect_id)
    if row is None:
        return {"status": "denied", "detail": "bot_click_denied"}
    if row.status == "pending":
        row.status = "collecting"
        await session.flush()
        try:
            await parser_client.post_bot_click(
                {
                    "source_key": row.source_key,
                    "message_id": row.message_id,
                    "callback_data_hash": row.callback_data_hash,
                    "collect_request_id": str(row.id),
                    "operator_id": row.operator_telegram_id,
                    "quiet_seconds": quiet_seconds,
                }
            )
        except parser_client.ParserClientError as exc:
            row.status = "unknown"
            row.error_code = exc.code or "bot_collect_timeout"
            await session.flush()
            return {"status": "unknown", "detail": "клик не повторяем"}
    try:
        state = await parser_client.get_bot_collect(str(row.id))
    except parser_client.ParserClientError as exc:
        row.status = "unknown"
        row.error_code = exc.code or "bot_collect_timeout"
        await session.flush()
        return {"status": "unknown", "detail": "клик не повторяем"}

    remote = str(state.get("state") or "unknown")
    if remote == "done" and isinstance(state.get("snapshot"), dict):
        result = await ingest_bot_price(
            session,
            source_key=row.source_key,
            ingest_channel="staff_click",
            payload=state["snapshot"],
            collect_request_id=row.id,
        )
        draft = await rebuild_today_draft(session, get_telegram_client())
        row.status = "done"
        await session.flush()
        return {
            "status": "done",
            "detail": "ok",
            "raw_price_id": result.raw_price_id,
            "draft_id": draft.get("draft_id"),
            "items": draft.get("items"),
        }
    if remote in {"denied"}:
        row.status = "denied"
        row.error_code = str(state.get("error_code") or "bot_click_denied")
        await session.flush()
        return {"status": "denied", "detail": row.error_code}
    row.status = "unknown"
    row.error_code = str(state.get("error_code") or "bot_collect_timeout")
    await session.flush()
    return {"status": "unknown", "detail": "клик не повторяем"}
