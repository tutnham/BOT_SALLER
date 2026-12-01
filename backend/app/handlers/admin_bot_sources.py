"""Экран «Боты-поставщик» в админ-боте. Клик чужой клавиатуры отсюда не исполняется."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    BusinessConnection,
    Supplier,
    SupplierBotButtonRef,
    SupplierBotCollectRequest,
    SupplierBotInbox,
    SupplierBotSourceRef,
)
from app.db.session import get_scheduler_session_factory
from app.handlers.admin_menu import (
    _PAGE_SIZE,
    _parser_short_dt,
    _send_or_edit,
    _send_parser_screen,
)
from app.services import admin_service, parser_client
from app.services.audit_service import record_admin_mutation
from app.services.daily_sku_price_service import business_date_only
from app.services.parser_diagnostics import REASONS
from app.services.supplier_bot_business import business_status_codes
from app.services.supplier_bot_clicks import (
    clicks_banned,
    execute_collect,
    prepare_click,
    remember_button,
    set_clicks_banned,
)
from app.telegram.client import TelegramClientProtocol, get_telegram_client
from app.telegram.keyboards import inline_keyboard, menu_button
from app.templates.messages_ru import render_template
from app.utils.connection_mask import mask_business_connection_id

_SOURCE_KEY = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,127}$")
_BOT_TASKS: set[asyncio.Task[None]] = set()
_FEED_PRESET: dict[str, Any] = {
    "business_tz": "Europe/Moscow",
    "expected_daily_time": "11:00",
    "window_minutes": 180,
    "quiet_period_seconds": 30,
    "min_parts": 1,
    "max_parts": 20,
    "allowed_content_types": ["text"],
    "require_complete": True,
    "max_age_hours": 8,
    "ignore_patterns": [],
}


def source_key_from_handle(handle: str) -> str | None:
    name = handle.strip()
    if name.startswith("@"):
        name = name[1:]
    name = name.lower()
    if not _SOURCE_KEY.fullmatch(name):
        return None
    return name


def enable_block_reason(payload: dict[str, Any]) -> str | None:
    """Включение без поставщика запрещено до вызова парсера."""
    if not payload.get("supplier_id"):
        return "нет поставщика"
    if not payload.get("feed"):
        return "не выбран паспорт ленты"
    return None


def source_is_listed(source: dict[str, Any]) -> bool:
    """Архивный бот в меню не показываем: удаление прячет его из списка."""
    return bool(source.get("source_key")) and not source.get("archived_at")


async def parser_bots_block(session: AsyncSession) -> tuple[list[str], list[str]]:
    lines: list[str] = []
    meta: list[str] = []
    ready, ready_payload = await parser_client.fetch_parser_ready()
    meta.append(f"Парсер: {'готов' if ready else ready_payload.get('status', 'не готов')}")
    if not get_settings().supplier_bot_ingest_enabled:
        meta.append(
            "Лента не читается: на tg-runtime нужен SUPPLIER_BOT_FEED_ENABLED=true, "
            "на backend — SUPPLIER_BOT_INGEST_ENABLED=true."
        )
    if not get_settings().supplier_bot_clicks_enabled:
        meta.append("Клики: нет транспорта")
    elif await clicks_banned(session):
        meta.append("Клики: запрещены")
    else:
        meta.append("Клики: разрешены")
    try:
        sources = await parser_client.list_bot_sources()
    except parser_client.ParserClientError as exc:
        raise exc
    today = business_date_only()
    unbound = 0
    for source in sources:
        if not source_is_listed(source):
            continue
        key = str(source.get("source_key") or "")
        supplier = await session.scalar(select(Supplier).where(Supplier.bot_source_key == key))
        if supplier is None:
            unbound += 1
            who = "не привязан"
        else:
            who = supplier.name
        inbox = await session.scalar(
            select(SupplierBotInbox)
            .where(SupplierBotInbox.source_key == key)
            .order_by(SupplierBotInbox.id.desc())
            .limit(1)
        )
        snap = "нет снимка"
        parts = "0/0"
        if inbox is not None:
            snap = _parser_short_dt(inbox.telegram_last_at or inbox.collected_at)
            parts = f"{inbox.parts_count}"
        clicks = await session.scalar(
            select(func.count(SupplierBotCollectRequest.id)).where(
                SupplierBotCollectRequest.source_key == key,
                SupplierBotCollectRequest.business_date == today,
            )
        )
        status = "пауза" if not source.get("enabled") else (inbox.freshness_status if inbox else "нет")
        username = source.get("bot_username") or key
        lines.append(
            f"@{username} · поставщик: {who} · снимок {snap} · частей {parts} · "
            f"кликов сегодня {int(clicks or 0)} · статус {status}"
        )
        if source.get("last_error_code"):
            meta.append(f"{key}: {source.get('last_error_code')}")
    if unbound:
        meta.append(f"Непривязанных: {unbound}")
    return lines, meta


async def bot_tab_rows(session: AsyncSession) -> list[list[dict[str, Any]]]:
    rows: list[list[dict[str, Any]]] = []
    try:
        sources = await parser_client.list_bot_sources()
    except parser_client.ParserClientError:
        sources = []
    for source in sources:
        if not source_is_listed(source):
            continue
        key = str(source["source_key"])
        ref = await _source_ref(session, key)
        username = str(source.get("bot_username") or key).lstrip("@")
        rows.append(
            [
                menu_button(f"@{username}"[:40], "bot_open", ref.id),
                menu_button("Удалить", "bot_del_ask", ref.id),
            ]
        )
    rows.extend(
        [
            [menu_button("▶ Собрать ленты", "parser_run", 2)],
            [
                menu_button("⏸ Пауза всех лент", "bot_pause"),
                menu_button("▶ Возобновить ленты", "bot_resume"),
            ],
            [
                menu_button("🚫 Запретить клики", "bot_ban"),
                menu_button("Разрешить клики", "bot_allow"),
            ],
            [menu_button("➕ Добавить бота", "bot_add")],
        ]
    )
    return rows


def _schedule(coro: Any) -> None:
    task = asyncio.create_task(coro)
    _BOT_TASKS.add(task)
    task.add_done_callback(_BOT_TASKS.discard)


async def run_bot_feeds(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    message_id: int | None,
) -> None:
    await record_admin_mutation(
        session,
        action="supplier_bot_feed_run",
        entity_type="job",
        entity_id="supplier_bot_sync",
        new_state={"chat_id": chat_id},
    )
    await _send_parser_screen(
        session,
        telegram,
        chat_id,
        tab=2,
        message_id=message_id,
        notice=render_template("admin_bot_run_started"),
    )
    _schedule(_finish_bot_feeds(chat_id))


async def _finish_bot_feeds(chat_id: int) -> None:
    from app.jobs import run_supplier_bot_sync
    from app.telegram.jobs_router import _run_locked

    telegram = get_telegram_client()
    text = "Сбор лент не запустился. Подробности в логах."
    try:
        factory = get_scheduler_session_factory()
        async with factory() as session:
            async def _runner(locked_session: AsyncSession, telegram_client: TelegramClientProtocol) -> dict[str, Any]:
                try:
                    sources = await parser_client.list_bot_sources()
                except parser_client.ParserClientError as exc:
                    return {"status": "error", "reason": str(exc)}
                for source in sources:
                    if not source.get("enabled"):
                        continue
                    key = str(source.get("source_key") or "")
                    if not key:
                        continue
                    try:
                        await parser_client.request_feed_snapshot(source_key=key)
                    except parser_client.ParserClientError:
                        logger.warning("feed snapshot request failed key={}", key)
                return await run_supplier_bot_sync(locked_session, telegram_client)

            result = await _run_locked(session, "supplier_bot_sync", _runner)
            if result.get("status") == "skipped" and result.get("reason") == "already_running":
                text = "Сбор лент уже выполняется."
            elif result.get("reason") == "ingest_disabled":
                text = "Приём ленты выключен (SUPPLIER_BOT_INGEST_ENABLED)."
            else:
                text = (
                    f"Ленты: записано {result.get('stored', 0)}, "
                    f"черновик {result.get('draft_id') or 'не создан'}."
                )
    except Exception:
        logger.exception("supplier bot feed run failed chat_id={}", chat_id)
    try:
        await telegram.send_message(chat_id, text)
    except Exception:
        logger.exception("supplier bot feed report failed chat_id={}", chat_id)


async def handle_bot_dialog_text(
    session: AsyncSession,
    dialog: Any,
    owner_id: int,
    chat_id: int,
    text: str,
    telegram: TelegramClientProtocol,
) -> str:
    state = dialog.state
    payload = dict(dialog.payload or {})
    if state == "await_bot_handle":
        key = source_key_from_handle(text)
        if key is None:
            await telegram.send_message(chat_id, render_template("admin_bot_not_ready", reason="username"))
            return "ok"
        payload["source_key"] = key
        payload["username"] = text.strip()
        await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_wizard", payload=payload)
        await _show_wizard(session, telegram, chat_id, payload)
        return "ok"
    return "ok"


async def handle_bot_action(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    action: str,
    arg: int,
    page: int,
    message_id: int | None,
) -> bool:
    if action == "bot_add":
        await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_handle", payload={})
        await _send_or_edit(
            telegram,
            chat_id=chat_id,
            text=render_template("admin_await_bot_handle"),
            message_id=message_id,
            markup=inline_keyboard([[menu_button("Отмена", "parser", 2)]]),
        )
        return True
    if action in {"bot_pause", "bot_resume", "bot_ban", "bot_allow"}:
        title = {
            "bot_pause": "Поставить все ленты на паузу?",
            "bot_resume": "Возобновить все ленты?",
            "bot_ban": "Запретить клики? Пассивный сбор останется.",
            "bot_allow": "Снова разрешить клики, если транспорт включён?",
        }[action]
        yes = {"bot_pause": "bot_pause_yes", "bot_resume": "bot_resume_yes", "bot_ban": "bot_ban_yes", "bot_allow": "bot_allow_yes"}[action]
        await _send_or_edit(
            telegram,
            chat_id=chat_id,
            text=title,
            message_id=message_id,
            markup=inline_keyboard(
                [[menu_button("Да", yes), menu_button("Нет", "parser", 2)]]
            ),
        )
        return True
    if action == "bot_pause_yes":
        count = await _set_all_enabled(session, enabled=False, actor=owner_id)
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id, notice=render_template("admin_bot_paused", count=count))
        return True
    if action == "bot_resume_yes":
        count = await _set_all_enabled(session, enabled=True, actor=owner_id)
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id, notice=f"Возобновлено: {count}")
        return True
    if action == "bot_ban_yes":
        await set_clicks_banned(session, banned=True, actor_telegram_id=owner_id)
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id, notice="Клики запрещены.")
        return True
    if action == "bot_allow_yes":
        await set_clicks_banned(session, banned=False, actor_telegram_id=owner_id)
        note = "Клики разрешены флагом оператора."
        if not get_settings().supplier_bot_clicks_enabled:
            note = "Локальный запрет снят. Транспорта нет: SUPPLIER_BOT_CLICKS_ENABLED выключен."
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id, notice=note)
        return True
    dialog = await admin_service.get_dialog(session, owner_id)
    payload = dict(dialog.payload or {}) if dialog is not None else {}
    if action == "bot_open":
        await _open_bot(session, telegram, chat_id, owner_id, arg, message_id)
        return True
    if action == "bot_del_ask":
        await _ask_delete(session, telegram, chat_id, arg, message_id)
        return True
    if action == "bot_del_yes":
        await _delete_bot(session, telegram, chat_id, owner_id, arg, message_id)
        return True
    if action == "bot_bind":
        back_ref = int(payload.get("ref_id") or 0) if payload.get("editing") else None
        await _send_supplier_pick(session, telegram, chat_id, page, message_id, back_ref=back_ref)
        return True
    if action == "bot_bind_pick":
        payload["supplier_id"] = page
        await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_wizard", payload=payload)
        if payload.get("editing"):
            await _rebind_supplier(session, telegram, chat_id, owner_id, payload, message_id)
        else:
            await _show_wizard(session, telegram, chat_id, payload, message_id=message_id)
        return True
    if action == "bot_feed":
        if payload.get("editing"):
            await _save_passport(session, telegram, chat_id, owner_id, payload, message_id)
            return True
        payload["feed"] = True
        await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_wizard", payload=payload)
        await _show_wizard(session, telegram, chat_id, payload, message_id=message_id)
        return True
    if action == "bot_enable":
        await _enable(session, telegram, chat_id, owner_id, payload, message_id)
        return True
    if action == "bot_disable":
        await _disable(session, telegram, chat_id, owner_id, arg, message_id)
        return True
    if action == "bot_diag":
        await _diag(session, telegram, chat_id, arg, message_id)
        return True
    if action == "bot_check":
        await _check_business(session, telegram, chat_id, arg, message_id)
        return True
    if action == "bot_buttons":
        await _buttons(session, telegram, chat_id, arg, page, message_id)
        return True
    if action == "bot_click":
        await _click(session, telegram, chat_id, owner_id, arg, page, message_id)
        return True
    if action == "bot_cancel":
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id)
        return True
    if action == "supplier_bot":
        supplier = await session.get(Supplier, arg)
        if supplier is None or not supplier.bot_source_key:
            await _send_or_edit(
                telegram,
                chat_id=chat_id,
                text="Бот прайса не привязан. Добавьте его на вкладке «Боты-поставщик».",
                message_id=message_id,
                markup=inline_keyboard([[menu_button("К поставщику", "supplier_detail", arg)]]),
            )
            return True
        ref = await _source_ref(session, supplier.bot_source_key)
        await _diag(session, telegram, chat_id, ref.id, message_id)
        return True
    return False


async def _source_ref(session: AsyncSession, source_key: str) -> SupplierBotSourceRef:
    row = await session.scalar(
        select(SupplierBotSourceRef).where(SupplierBotSourceRef.source_key == source_key)
    )
    if row is None:
        row = SupplierBotSourceRef(source_key=source_key)
        session.add(row)
        await session.flush()
    return row


async def _show_wizard(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    payload: dict[str, Any],
    *,
    message_id: int | None = None,
) -> None:
    reason = enable_block_reason(payload)
    text = (
        f"Бот {payload.get('username') or payload.get('source_key')}\n"
        "Автоматических сообщений и кликов их боту не отправляем.\n"
        f"Поставщик: {payload.get('supplier_id') or 'не выбран'}\n"
        f"Паспорт ленты: {'выбран' if payload.get('feed') else 'нет'}\n"
        f"Включение: {'можно' if reason is None else reason}"
    )
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=text,
        message_id=message_id,
        markup=inline_keyboard(
            [
                [menu_button("Привязать поставщика", "bot_bind")],
                [menu_button("Паспорт ленты", "bot_feed")],
                [menu_button("Включить", "bot_enable")],
                [menu_button("Назад", "parser", 2)],
            ]
        ),
    )


def _clear_bot_binding(supplier: Supplier) -> None:
    supplier.bot_enabled = False
    supplier.bot_source_key = None
    supplier.bot_peer_id = None
    supplier.bot_business_connection_id = None


async def _open_bot(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    ref_id: int,
    message_id: int | None,
) -> None:
    ref = await session.get(SupplierBotSourceRef, ref_id)
    if ref is None:
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id)
        return
    try:
        remote = await parser_client.get_bot_source(ref.source_key)
    except parser_client.ParserClientError as exc:
        await telegram.send_message(chat_id, render_template("admin_bot_sources_error", detail=str(exc)))
        return
    if not source_is_listed(remote):
        await _send_parser_screen(
            session,
            telegram,
            chat_id,
            tab=2,
            message_id=message_id,
            notice=render_template("admin_bot_deleted"),
        )
        return
    supplier = await session.scalar(select(Supplier).where(Supplier.bot_source_key == ref.source_key))
    payload = {
        "source_key": ref.source_key,
        "username": remote.get("bot_username") or ref.source_key,
        "supplier_id": supplier.id if supplier is not None else remote.get("backend_supplier_id"),
        "feed": bool(remote.get("feed")),
        "editing": True,
        "ref_id": ref.id,
        "enabled": bool(remote.get("enabled")),
    }
    await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_wizard", payload=payload)
    await _show_bot_card(session, telegram, chat_id, payload, message_id=message_id)


async def _show_bot_card(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    payload: dict[str, Any],
    *,
    message_id: int | None = None,
    notice: str | None = None,
) -> None:
    supplier_id = payload.get("supplier_id")
    supplier = await session.get(Supplier, int(supplier_id)) if supplier_id else None
    who = supplier.name if supplier is not None else "не выбран"
    state = "включён" if payload.get("enabled") else "выключен"
    text = (
        f"Бот @{str(payload.get('username') or payload.get('source_key')).lstrip('@')}\n"
        f"Поставщик: {who}\n"
        f"Паспорт ленты: {'записан' if payload.get('feed') else 'нет'}\n"
        f"Статус: {state}"
    )
    if notice:
        text = f"{notice}\n\n{text}"
    ref_id = int(payload.get("ref_id") or 0)
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=text,
        message_id=message_id,
        markup=inline_keyboard(
            [
                [menu_button("Сменить поставщика", "bot_bind")],
                [menu_button("Паспорт ленты", "bot_feed")],
                [menu_button("Включить", "bot_enable")],
                [menu_button("Удалить", "bot_del_ask", ref_id)],
                [menu_button("Назад", "parser", 2)],
            ]
        ),
    )


async def _ask_delete(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    ref_id: int,
    message_id: int | None,
) -> None:
    ref = await session.get(SupplierBotSourceRef, ref_id)
    label = ref.source_key if ref is not None else "бота"
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=f"Удалить @{label}? Лента перестанет читаться.",
        message_id=message_id,
        markup=inline_keyboard(
            [
                [menu_button("Да, удалить", "bot_del_yes", ref_id)],
                [menu_button("Нет", "bot_open", ref_id)],
            ]
        ),
    )


async def _delete_bot(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    ref_id: int,
    message_id: int | None,
) -> None:
    ref = await session.get(SupplierBotSourceRef, ref_id)
    if ref is None:
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id)
        return
    key = ref.source_key
    try:
        await parser_client.patch_bot_source(key, {"archive": True, "enabled": False})
    except parser_client.ParserClientError as exc:
        await telegram.send_message(chat_id, render_template("admin_bot_sources_error", detail=str(exc)))
        return
    supplier = await session.scalar(select(Supplier).where(Supplier.bot_source_key == key))
    if supplier is not None:
        _clear_bot_binding(supplier)
    await record_admin_mutation(
        session,
        action="supplier_bot_delete",
        entity_type="supplier_bot",
        entity_id=key,
        actor_telegram_id=owner_id,
        new_state={"source_key": key, "archived": True},
    )
    await admin_service.clear_dialog(session, owner_id)
    await session.flush()
    await _send_parser_screen(
        session,
        telegram,
        chat_id,
        tab=2,
        message_id=message_id,
        notice=render_template("admin_bot_deleted"),
    )


async def _rebind_supplier(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    payload: dict[str, Any],
    message_id: int | None,
) -> None:
    key = str(payload.get("source_key") or "")
    supplier = await session.get(Supplier, int(payload["supplier_id"]))
    if supplier is None or not key:
        await telegram.send_message(chat_id, render_template("admin_bot_not_ready", reason="поставщик не найден"))
        return
    taken = await session.scalar(
        select(Supplier).where(Supplier.bot_source_key == key, Supplier.id != supplier.id)
    )
    if taken is not None:
        await telegram.send_message(chat_id, render_template("admin_bot_taken"))
        return
    try:
        remote = await parser_client.patch_bot_source(key, {"backend_supplier_id": supplier.id})
    except parser_client.ParserClientError as exc:
        detail = "этот поставщик уже привязан к другому боту" if "409" in str(exc) else str(exc)
        await telegram.send_message(chat_id, render_template("admin_bot_sources_error", detail=detail))
        return
    previous = await session.scalar(select(Supplier).where(Supplier.bot_source_key == key))
    if previous is not None and previous.id != supplier.id:
        _clear_bot_binding(previous)
    supplier.bot_source_key = key
    supplier.bot_peer_id = remote.get("bot_peer_id")
    supplier.bot_enabled = bool(remote.get("enabled"))
    payload["enabled"] = supplier.bot_enabled
    payload["feed"] = bool(remote.get("feed")) or bool(payload.get("feed"))
    await record_admin_mutation(
        session,
        action="supplier_bot_rebind",
        entity_type="supplier",
        entity_id=str(supplier.id),
        actor_telegram_id=owner_id,
        new_state={"source_key": key},
    )
    await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_wizard", payload=payload)
    await session.flush()
    await _show_bot_card(
        session,
        telegram,
        chat_id,
        payload,
        message_id=message_id,
        notice=render_template("admin_bot_supplier_changed", label=key, supplier_id=supplier.id),
    )


async def _save_passport(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    payload: dict[str, Any],
    message_id: int | None,
) -> None:
    key = str(payload.get("source_key") or "")
    if not key:
        await _show_wizard(session, telegram, chat_id, payload, message_id=message_id)
        return
    try:
        await parser_client.patch_bot_source(
            key,
            {"feed": _FEED_PRESET, "scenario_version": "feed.v1"},
        )
    except parser_client.ParserClientError as exc:
        await telegram.send_message(chat_id, render_template("admin_bot_sources_error", detail=str(exc)))
        return
    payload["feed"] = True
    await admin_service.set_dialog(session, telegram_id=owner_id, state="await_bot_wizard", payload=payload)
    await _show_bot_card(
        session,
        telegram,
        chat_id,
        payload,
        message_id=message_id,
        notice=render_template("admin_bot_passport_saved"),
    )


async def _send_supplier_pick(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    page: int,
    message_id: int | None,
    *,
    back_ref: int | None = None,
) -> None:
    rows = (await session.scalars(select(Supplier).where(Supplier.active.is_(True)).order_by(Supplier.id))).all()
    start = page * _PAGE_SIZE
    chunk = rows[start : start + _PAGE_SIZE]
    buttons = [
        [menu_button(supplier.name[:40], "bot_bind_pick", page=supplier.id)]
        for supplier in chunk
    ]
    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(menu_button("◀ Назад", "bot_bind", page=page - 1))
    if start + _PAGE_SIZE < len(rows):
        nav.append(menu_button("Вперед ▶", "bot_bind", page=page + 1))
    if nav:
        buttons.append(nav)
    if back_ref:
        buttons.append([menu_button("Назад", "bot_open", back_ref)])
    else:
        buttons.append([menu_button("Назад", "parser", 2)])
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text="Выберите поставщика для бота прайса.",
        message_id=message_id,
        markup=inline_keyboard(buttons),
    )


def peer_wait_reason(remote: dict[str, Any]) -> str | None:
    """Текст отказа, если парсер ещё не подтвердил, что это бот."""
    state = str(remote.get("peer_resolve_state") or "")
    kind = remote.get("peer_kind")
    if state == "resolved" and kind not in {"bot", "user"}:
        return render_template("admin_bot_not_ready", reason=str(kind or "не бот"))
    if state == "failed":
        code = remote.get("peer_resolve_error") or remote.get("last_error_code") or "не проверен"
        return render_template("admin_bot_not_ready", reason=str(code))
    if state != "resolved":
        return render_template("admin_bot_peer_pending")
    return None


async def _wait_resolved_peer(source_key: str) -> dict[str, Any]:
    """Проверка идёт в tg-runtime, не в этом запросе. Ждём несколько циклов."""
    remote = await parser_client.get_bot_source(source_key)
    for _ in range(5):
        if str(remote.get("peer_resolve_state") or "") in {"resolved", "failed"}:
            return remote
        await asyncio.sleep(2)
        remote = await parser_client.get_bot_source(source_key)
    return remote


async def _enable(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    payload: dict[str, Any],
    message_id: int | None,
) -> None:
    reason = enable_block_reason(payload)
    if reason is not None:
        await _send_or_edit(
            telegram,
            chat_id=chat_id,
            text=render_template("admin_bot_not_ready", reason=reason),
            message_id=message_id,
            markup=inline_keyboard([[menu_button("Назад", "parser", 2)]]),
        )
        return
    key = str(payload["source_key"])
    supplier = await session.get(Supplier, int(payload["supplier_id"]))
    if supplier is None:
        await telegram.send_message(chat_id, render_template("admin_bot_not_ready", reason="поставщик не найден"))
        return
    taken = await session.scalar(
        select(Supplier).where(Supplier.bot_source_key == key, Supplier.id != supplier.id)
    )
    if taken is not None:
        await telegram.send_message(chat_id, render_template("admin_bot_taken"))
        return
    body = {
        "source_key": key,
        "bot_username": payload.get("username"),
        "backend_supplier_id": supplier.id,
        "scenario_version": "feed.v1",
        "feed": _FEED_PRESET,
        "consent_ref": "operator",
        "approved_by": str(owner_id),
        "approved_at": datetime.now(UTC).isoformat(),
        "enabled": False,
    }
    try:
        try:
            await parser_client.create_bot_source(body)
        except parser_client.ParserClientError as exc:
            if "parser_http_409" not in str(exc):
                raise
        await parser_client.resolve_bot_peer(key)
        remote = await _wait_resolved_peer(key)
    except parser_client.ParserClientError as exc:
        await telegram.send_message(chat_id, render_template("admin_bot_sources_error", detail=str(exc)))
        return
    blocked = peer_wait_reason(remote)
    if blocked is not None:
        await telegram.send_message(chat_id, blocked)
        return
    await parser_client.patch_bot_source(
        key,
        {
            "enabled": True,
            "archive": False,
            "feed": _FEED_PRESET,
            "scenario_version": "feed.v1",
        },
    )
    connection = await session.scalar(
        select(BusinessConnection).where(BusinessConnection.is_enabled.is_(True)).limit(1)
    )
    supplier.bot_source_key = key
    supplier.bot_peer_id = remote.get("bot_peer_id")
    supplier.bot_enabled = True
    if connection is not None:
        supplier.bot_business_connection_id = connection.business_connection_id
    await record_admin_mutation(
        session,
        action="supplier_bot_enable",
        entity_type="supplier",
        entity_id=str(supplier.id),
        actor_telegram_id=owner_id,
        new_state={"source_key": key},
    )
    await admin_service.clear_dialog(session, owner_id)
    await session.flush()
    await _send_parser_screen(
        session,
        telegram,
        chat_id,
        tab=2,
        message_id=message_id,
        notice=render_template("admin_bot_bound", label=key, supplier_id=supplier.id),
    )


async def _disable(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    supplier_id: int,
    message_id: int | None,
) -> None:
    supplier = await session.get(Supplier, supplier_id)
    if supplier is None or not supplier.bot_source_key:
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id)
        return
    key = supplier.bot_source_key
    try:
        await parser_client.patch_bot_source(key, {"enabled": False})
    except parser_client.ParserClientError as exc:
        await telegram.send_message(chat_id, render_template("admin_bot_sources_error", detail=str(exc)))
        return
    supplier.bot_enabled = False
    supplier.bot_source_key = None
    supplier.bot_peer_id = None
    supplier.bot_business_connection_id = None
    await record_admin_mutation(
        session,
        action="supplier_bot_disable",
        entity_type="supplier",
        entity_id=str(supplier.id),
        actor_telegram_id=owner_id,
        new_state={"source_key": key, "enabled": False},
    )
    await session.flush()
    await _send_parser_screen(
        session,
        telegram,
        chat_id,
        tab=2,
        message_id=message_id,
        notice=render_template("admin_bot_unbound"),
    )


async def _set_all_enabled(session: AsyncSession, *, enabled: bool, actor: int) -> int:
    sources = await parser_client.list_bot_sources()
    count = 0
    for source in sources:
        key = str(source.get("source_key") or "")
        if not key:
            continue
        await parser_client.patch_bot_source(key, {"enabled": enabled})
        supplier = await session.scalar(select(Supplier).where(Supplier.bot_source_key == key))
        if supplier is not None:
            supplier.bot_enabled = enabled
        count += 1
    await record_admin_mutation(
        session,
        action="supplier_bot_pause" if not enabled else "supplier_bot_resume",
        entity_type="supplier_bot",
        entity_id="feeds",
        actor_telegram_id=actor,
        new_state={"enabled": enabled, "count": count},
    )
    await session.flush()
    return count


async def _diag(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    source_ref_id: int,
    message_id: int | None,
) -> None:
    ref = await session.get(SupplierBotSourceRef, source_ref_id)
    if ref is None:
        await _send_parser_screen(session, telegram, chat_id, tab=2, message_id=message_id)
        return
    inbox = await session.scalar(
        select(SupplierBotInbox)
        .where(SupplierBotInbox.source_key == ref.source_key)
        .order_by(SupplierBotInbox.id.desc())
        .limit(1)
    )
    supplier = await session.scalar(select(Supplier).where(Supplier.bot_source_key == ref.source_key))
    codes = await business_status_codes(session, supplier) if supplier is not None else ["business_not_included"]
    business = ", ".join(REASONS.get(code, code) for code in codes) or "подключён"
    age = "—"
    if inbox is not None and inbox.telegram_last_at is not None:
        seconds = int((datetime.now(UTC) - inbox.telegram_last_at).total_seconds())
        age = f"{seconds // 60} мин"
    click = await session.scalar(
        select(SupplierBotCollectRequest)
        .where(SupplierBotCollectRequest.source_key == ref.source_key)
        .order_by(SupplierBotCollectRequest.created_at.desc())
        .limit(1)
    )
    text = render_template(
        "admin_bot_feed_state",
        source_key=ref.source_key,
        parts=inbox.parts_count if inbox else 0,
        age=age,
        completeness=inbox.completeness_status if inbox else "нет",
        freshness=inbox.freshness_status if inbox else "нет",
        business=business,
        click_error=(click.error_code if click and click.error_code else "нет"),
    )
    rows = [
        [menu_button("Кнопки", "bot_buttons", ref.id)],
        [menu_button("Проверить канал", "bot_check", ref.id)],
    ]
    if supplier is not None:
        rows.append([menu_button("Отвязать", "bot_disable", supplier.id)])
    rows.append([menu_button("Назад", "parser", 2)])
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=text,
        message_id=message_id,
        markup=inline_keyboard(rows),
    )


async def _check_business(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    source_ref_id: int,
    message_id: int | None,
) -> None:
    ref = await session.get(SupplierBotSourceRef, source_ref_id)
    supplier = None
    if ref is not None:
        supplier = await session.scalar(select(Supplier).where(Supplier.bot_source_key == ref.source_key))
    if supplier is None:
        text = REASONS["business_not_included"]
    else:
        codes = await business_status_codes(session, supplier)
        masked = mask_business_connection_id(supplier.bot_business_connection_id)
        lines = [f"Подключение: {masked}"]
        lines.extend(REASONS.get(code, code) for code in codes)
        if "business_window_expired" in codes:
            lines.append(render_template("admin_business_window_expired"))
        text = "\n".join(lines) if lines else "Канал на месте. Сообщение боту поставщика не отправлялось."
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=text,
        message_id=message_id,
        markup=inline_keyboard([[menu_button("Назад", "parser", 2)]]),
    )


async def _buttons(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    source_ref_id: int,
    page: int,
    message_id: int | None,
) -> None:
    ref = await session.get(SupplierBotSourceRef, source_ref_id)
    if ref is None:
        return
    note = ""
    buttons: list[dict[str, Any]] = []
    if not get_settings().supplier_bot_clicks_enabled:
        note = "нет транспорта"
    else:
        try:
            buttons = await parser_client.get_bot_buttons(ref.source_key)
        except parser_client.ParserClientError as exc:
            if exc.code == "clicks_transport_missing":
                note = "нет транспорта"
            else:
                note = str(exc)
    day = business_date_only()
    rows: list[list[dict[str, Any]]] = []
    visible = [item for item in buttons if item.get("kind") == "callback"]
    start = page * _PAGE_SIZE
    for item in visible[start : start + _PAGE_SIZE]:
        callback = str(item.get("callback_data") or "")
        message = int(item.get("message_id") or 0)
        label = str(item.get("text") or "кнопка")[:30]
        stored = await remember_button(
            session,
            source_ref_id=ref.id,
            message_id=message,
            callback_data=callback,
            button_text=label,
            business_date=day,
        )
        if stored is None:
            label = f"{label} · конфликт"
            rows.append([menu_button(label, "bot_cancel", ref.id)])
            continue
        rows.append([menu_button(label, "bot_click", ref.id, page=stored.button_hash)])
    if note:
        rows = [[menu_button("Назад", "parser", 2)]]
    else:
        rows.append([menu_button("Назад", "parser", 2)])
    message_at = "—"
    if buttons:
        message_at = str(buttons[0].get("message_id"))
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=render_template(
            "admin_bot_buttons_screen",
            source_key=ref.source_key,
            message_at=message_at,
            body_block=note or f"Кнопок: {len(visible)}",
            transport_note=note,
        ),
        message_id=message_id,
        markup=inline_keyboard(rows),
    )


async def _click(
    session: AsyncSession,
    telegram: TelegramClientProtocol,
    chat_id: int,
    owner_id: int,
    source_ref_id: int,
    hashed: int,
    message_id: int | None,
) -> None:
    if not get_settings().supplier_bot_clicks_enabled:
        await _send_or_edit(
            telegram,
            chat_id=chat_id,
            text=render_template("admin_bot_collect_denied", reason="нет транспорта"),
            message_id=message_id,
            markup=inline_keyboard([[menu_button("Назад", "parser", 2)]]),
        )
        return
    ref = await session.get(SupplierBotSourceRef, source_ref_id)
    if ref is None:
        return
    day = business_date_only()
    button = await session.scalar(
        select(SupplierBotButtonRef).where(
            SupplierBotButtonRef.source_ref_id == ref.id,
            SupplierBotButtonRef.button_hash == hashed,
            SupplierBotButtonRef.business_date == day,
        )
    )
    if button is None:
        await telegram.send_message(chat_id, render_template("admin_bot_collect_denied", reason="кнопка не найдена"))
        return
    try:
        source = await parser_client.get_bot_source(ref.source_key)
    except parser_client.ParserClientError as exc:
        await telegram.send_message(chat_id, render_template("admin_bot_collect_denied", reason=str(exc)))
        return
    allow = source.get("button_allowlist")
    decision = await prepare_click(
        session,
        source_key=ref.source_key,
        message_id=button.message_id,
        callback_data=button.callback_data,
        button_text=button.button_text or button.callback_data,
        kind="callback",
        allowlist=allow if isinstance(allow, list) else [],
        enabled=bool(source.get("enabled")),
        consent_ref=source.get("consent_ref") if isinstance(source.get("consent_ref"), str) else None,
        operator_telegram_id=owner_id,
    )
    if decision.status == "denied" or decision.collect_id is None:
        await _send_or_edit(
            telegram,
            chat_id=chat_id,
            text=render_template("admin_bot_collect_denied", reason=REASONS.get(decision.detail, decision.detail)),
            message_id=message_id,
            markup=inline_keyboard([[menu_button("Назад", "parser", 2)]]),
        )
        return
    if not decision.created:
        note = "клик не повторяем" if decision.detail == "клик не повторяем" else f"Уже есть сбор: {decision.status}"
        await _send_or_edit(
            telegram,
            chat_id=chat_id,
            text=note,
            message_id=message_id,
            markup=inline_keyboard([[menu_button("Назад", "parser", 2)]]),
        )
        return
    await _send_or_edit(
        telegram,
        chat_id=chat_id,
        text=render_template("admin_bot_collect_started"),
        message_id=message_id,
        markup=inline_keyboard([[menu_button("Назад", "parser", 2)]]),
    )
    collect_id = decision.collect_id
    quiet = get_settings().supplier_bot_collect_quiet_seconds

    async def _run() -> None:
        factory = get_scheduler_session_factory()
        async with factory() as background:
            try:
                outcome = await asyncio.wait_for(
                    execute_collect(
                        background,
                        collect_id,
                        quiet_seconds=quiet,
                    ),
                    timeout=get_settings().supplier_bot_collect_timeout_seconds,
                )
                await background.commit()
            except TimeoutError:
                outcome = {"status": "unknown", "detail": "клик не повторяем"}
            text_out = (
                render_template(
                    "admin_bot_collect_result",
                    items=outcome.get("items") or 0,
                    draft=outcome.get("draft_id") or "нет",
                )
                if outcome.get("status") == "done"
                else render_template(
                    "admin_bot_collect_denied",
                    reason=outcome.get("detail") or "клик не повторяем",
                )
            )
            try:
                await get_telegram_client().send_message(chat_id, text_out)
            except Exception:
                logger.exception("collect result not delivered")

    _schedule(_run())


def bot_label(supplier: Supplier) -> str:
    if not supplier.bot_source_key:
        return "не привязан"
    state = "включён" if supplier.bot_enabled else "выключен"
    return f"{supplier.bot_source_key} ({state})"
