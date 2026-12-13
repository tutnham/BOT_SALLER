"""Webhook: /start, кнопки фото, приём снимка, статус заказа."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import ShopManualDraft, ShopOrder, ShopProduct
from app.services.order_flow import deliver_customer_card, deliver_staff_card
from app.services.orders import order_card
from app.services.photos import (
    apply_shared_photo,
    category_keyboard,
    color_at,
    edit_category_keyboard,
    fill_shared_photo_gaps,
    image_map,
    largest_file_id,
    listed_photo_slots,
    manual_category_keyboard,
    parse_callback,
    photo_button_label,
    photo_match_key,
    product_keyboard,
    variant_colors,
)
from app.services.projection import FAMILY_LABELS, parse_price
from app.services.sync_service import missing_photo_products, photographed_products
from app.telegram.client import TelegramClient, TelegramSendError


def _chat_id(payload: dict) -> int | None:
    chat = payload.get("chat")
    if isinstance(chat, dict) and chat.get("id") is not None:
        return int(chat["id"])
    return None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def handle_update(
    session: AsyncSession,
    telegram: TelegramClient,
    update: dict,
    settings: Settings,
) -> None:
    if isinstance(update.get("callback_query"), dict):
        await _on_callback(session, telegram, update["callback_query"], settings)
        return
    message = update.get("message")
    if not isinstance(message, dict):
        return
    if isinstance(message.get("photo"), list):
        await _on_photo(session, telegram, message, settings)
        return
    message_text = message.get("text")
    if isinstance(message_text, str) and message_text.startswith("/start"):
        await _on_start(session, telegram, message, settings)
        return
    if isinstance(message_text, str):
        await _on_manual_text(session, telegram, message, message_text, settings)


def _user_id(payload: dict) -> int | None:
    user = payload.get("from") if isinstance(payload.get("from"), dict) else {}
    if user.get("id") is None:
        return None
    return int(user["id"])


async def _is_owner(
    session: AsyncSession, telegram: TelegramClient, user_id: int, settings: Settings
) -> bool:
    try:
        found = await session.execute(
            text("SELECT 1 FROM owners WHERE telegram_id = :telegram_id LIMIT 1"),
            {"telegram_id": user_id},
        )
    except DBAPIError as exc:
        await session.rollback()
        reason = str(exc).splitlines()[0][:300]
        logger.error("owners lookup failed: {}", reason)
        chat_id = settings.shop_owners_chat_id
        if chat_id is None:
            return False
        try:
            await telegram.send_message(chat_id, f"Чтение owners сломалось, причина {reason}")
        except TelegramSendError:
            logger.error("owners lookup failed and alert was not sent: {}", reason)
        return False
    return found.first() is not None


async def _can_add_photo(
    session: AsyncSession,
    telegram: TelegramClient,
    settings: Settings,
    chat_id: int,
    user_id: int | None,
) -> bool:
    if settings.shop_owners_chat_id is not None and chat_id == settings.shop_owners_chat_id:
        return True
    if user_id is None or chat_id != user_id:
        return False
    return await _is_owner(session, telegram, user_id, settings)


# user_id -> (chat_id, message_id, family). family пустой — экран категорий.
_list_target: dict[int, tuple[int, int, str]] = {}


def _family_of(row: ShopProduct) -> str:
    code = (row.family or "").strip()
    return code or "other"


async def _paint_photo_menu(
    session: AsyncSession,
    telegram: TelegramClient,
    chat_id: int,
    *,
    family: str = "",
    page: int = 0,
    edit_message_id: int | None = None,
    user_id: int | None = None,
) -> None:
    edit_mode = family == "edit" or family.startswith("edit:")
    shown_family = family.removeprefix("edit:") if edit_mode else family
    if shown_family == "edit":
        shown_family = ""
    active = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.active.is_(True)))).all()
    )
    if fill_shared_photo_gaps(active):
        await session.commit()
    rows = await (photographed_products(session) if edit_mode else missing_photo_products(session))
    if shown_family:
        visible = [row for row in rows if _family_of(row) == shown_family]
        if visible:
            slots = listed_photo_slots(visible, filled=edit_mode)
            caption, markup = product_keyboard(slots, shown_family, page, replace=edit_mode)
            shown_family = f"edit:{shown_family}" if edit_mode else shown_family
        else:
            shown_family = "edit" if edit_mode else ""
            caption, markup = (
                edit_category_keyboard([_family_of(row) for row in rows])
                if edit_mode
                else category_keyboard([_family_of(row) for row in rows])
            )
    else:
        shown_family = "edit" if edit_mode else ""
        caption, markup = (
            edit_category_keyboard([_family_of(row) for row in rows])
            if edit_mode
            else category_keyboard([_family_of(row) for row in rows])
        )
    shown_id = edit_message_id
    if shown_id is not None:
        try:
            await telegram.edit_message_text(chat_id, shown_id, caption, reply_markup=markup)
        except TelegramSendError:
            shown_id = await telegram.send_message(chat_id, caption, reply_markup=markup)
    else:
        shown_id = await telegram.send_message(chat_id, caption, reply_markup=markup)
    if user_id is not None and shown_id is not None:
        _list_target[user_id] = (chat_id, int(shown_id), shown_family)


async def _on_start(
    session: AsyncSession, telegram: TelegramClient, message: dict, settings: Settings
) -> None:
    chat_id = _chat_id(message)
    if chat_id is None:
        return
    markup = None
    if settings.miniapp_url:
        markup = {
            "inline_keyboard": [
                [{"text": "Открыть витрину", "web_app": {"url": settings.miniapp_url}}]
            ]
        }
    await telegram.send_message(
        chat_id,
        "Витрина техники. Откройте каталог и оформите заказ.",
        reply_markup=markup,
    )
    user_id = _user_id(message)
    if user_id is not None and chat_id == user_id and await _is_owner(session, telegram, user_id, settings):
        await _paint_photo_menu(session, telegram, chat_id, user_id=user_id)


async def _answer(telegram: TelegramClient, callback_id: str, notice: str | None = None) -> None:
    try:
        await telegram.answer_callback_query(callback_id, text=notice)
    except TelegramSendError:
        logger.info("callback answer skipped")


async def _on_callback(
    session: AsyncSession,
    telegram: TelegramClient,
    callback: dict,
    settings: Settings,
) -> None:
    callback_id = str(callback.get("id") or "")
    parsed = parse_callback(str(callback.get("data") or ""))
    message = callback.get("message") if isinstance(callback.get("message"), dict) else {}
    chat_id = _chat_id(message)
    user = callback.get("from") if isinstance(callback.get("from"), dict) else {}
    user_id = int(user["id"]) if user.get("id") is not None else None
    if parsed is None or chat_id is None:
        await _answer(telegram, callback_id)
        return
    kind = parsed[0]
    if kind in {"img", "page", "cat", "back", "edit", "editcat", "editpage", "replace", "add", "addfam"}:
        if not await _can_add_photo(session, telegram, settings, chat_id, user_id):
            await _answer(telegram, callback_id, "Только в чате владельцев")
            return
        raw_id = message.get("message_id")
        message_id = int(raw_id) if raw_id is not None else None
        if kind == "add":
            await _start_manual(session, telegram, chat_id, user_id)
            await _answer(telegram, callback_id)
            return
        if kind == "addfam":
            await _choose_manual_family(session, telegram, chat_id, user_id, parsed[1])
            await _answer(telegram, callback_id)
            return
        if kind == "edit":
            await _paint_photo_menu(
                session,
                telegram,
                chat_id,
                family="edit",
                edit_message_id=message_id,
                user_id=user_id,
            )
            await _answer(telegram, callback_id)
            return
        if kind == "editcat":
            await _paint_photo_menu(
                session,
                telegram,
                chat_id,
                family=f"edit:{parsed[1]}",
                edit_message_id=message_id,
                user_id=user_id,
            )
            await _answer(telegram, callback_id)
            return
        if kind == "editpage":
            await _paint_photo_menu(
                session,
                telegram,
                chat_id,
                family=f"edit:{parsed[1]}",
                page=int(parsed[2]),
                edit_message_id=message_id,
                user_id=user_id,
            )
            await _answer(telegram, callback_id)
            return
        if kind == "cat":
            await _paint_photo_menu(
                session,
                telegram,
                chat_id,
                family=parsed[1],
                edit_message_id=message_id,
                user_id=user_id,
            )
            await _answer(telegram, callback_id)
            return
        if kind == "back":
            await _paint_photo_menu(
                session,
                telegram,
                chat_id,
                edit_message_id=message_id,
                user_id=user_id,
            )
            await _answer(telegram, callback_id)
            return
        if kind == "page":
            await _paint_photo_menu(
                session,
                telegram,
                chat_id,
                family=parsed[1],
                page=int(parsed[2]),
                edit_message_id=message_id,
                user_id=user_id,
            )
            await _answer(telegram, callback_id)
            return
        await _arm_photo(
            session,
            telegram,
            int(parsed[1]),
            int(parsed[2]),
            chat_id,
            user_id,
            settings,
            replace=kind == "replace",
        )
        if user_id is not None and message_id is not None:
            current = _list_target.get(user_id)
            family = current[2] if current is not None else ""
            _list_target[user_id] = (chat_id, message_id, family)
        await _answer(telegram, callback_id, "Пришлите фото сюда")
        return
    if kind == "ord" and parsed[1] == "retry":
        if settings.shop_owners_chat_id is None or chat_id != settings.shop_owners_chat_id:
            await _answer(telegram, callback_id, "Только в чате владельцев")
            return
        order = await session.get(ShopOrder, int(parsed[2]))
        if order is not None:
            await deliver_staff_card(
                session,
                telegram,
                order,
                staff_chat_id=settings.shop_staff_chat_id,
                owners_chat_id=settings.shop_owners_chat_id,
            )
            await deliver_customer_card(
                session,
                telegram,
                order,
                owners_chat_id=settings.shop_owners_chat_id,
            )
        await _answer(telegram, callback_id)
        return
    if settings.shop_staff_chat_id is None or chat_id != settings.shop_staff_chat_id:
        await _answer(telegram, callback_id, "Только в чате сотрудников")
        return
    await _set_order_status(session, telegram, chat_id, int(parsed[2]), parsed[1])
    await _answer(telegram, callback_id)


async def _arm_photo(
    session: AsyncSession,
    telegram: TelegramClient,
    product_id: int,
    color_index: int,
    chat_id: int,
    user_id: int | None,
    settings: Settings,
    *,
    replace: bool = False,
) -> None:
    if user_id is None:
        return
    product = await session.get(ShopProduct, product_id)
    if product is None or not product.active:
        return
    color = color_at(product.variants, color_index)
    images = image_map(product)
    if images.get(color) and not replace:
        await telegram.send_message(
            chat_id, f"Фото уже есть: {photo_button_label(product.title, product.variants, color)}"
        )
        return
    until = datetime.now(UTC) + timedelta(minutes=settings.photo_wait_minutes)
    await session.execute(
        update(ShopProduct)
        .where(ShopProduct.awaiting_photo_user_id == user_id)
        .values(awaiting_photo_user_id=None, awaiting_photo_until=None, awaiting_photo_color=None)
    )
    product.awaiting_photo_user_id = user_id
    product.awaiting_photo_until = until
    product.awaiting_photo_color = color
    await session.commit()
    label = photo_button_label(product.title, product.variants, color)
    verb = "Жду новое фото" if replace else "Жду фото"
    await telegram.send_message(
        chat_id,
        f"{verb} для «{label}». Пришлите одним сообщением.",
    )


async def _on_photo(
    session: AsyncSession,
    telegram: TelegramClient,
    message: dict,
    settings: Settings,
) -> None:
    chat_id = _chat_id(message)
    user_id = _user_id(message)
    if chat_id is None or user_id is None:
        return
    if not await _can_add_photo(session, telegram, settings, chat_id, user_id):
        return
    file_id = largest_file_id(message["photo"])
    if not file_id:
        return
    now = datetime.now(UTC)
    waiting = list(
        (
            await session.scalars(
                select(ShopProduct).where(ShopProduct.awaiting_photo_user_id == user_id)
            )
        ).all()
    )
    fresh = [
        row
        for row in waiting
        if _as_utc(row.awaiting_photo_until) is not None and _as_utc(row.awaiting_photo_until) > now
    ]
    if not fresh:
        if await _finish_manual(session, telegram, chat_id, user_id, file_id):
            return
        await telegram.send_message(chat_id, "Сначала нажмите кнопку позиции.")
        return
    product = max(fresh, key=lambda row: _as_utc(row.awaiting_photo_until) or now)
    color = product.awaiting_photo_color or ""
    key = photo_match_key(product.title, product.variants, color)
    replaced = any(
        image_map(product).get(item)
        for item in (variant_colors(product.variants) or [""])
        if photo_match_key(product.title, product.variants, item) == key
    )
    active = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.active.is_(True)))).all()
    )
    apply_shared_photo(active, key=key, file_id=file_id, overwrite=True)
    product.awaiting_photo_user_id = None
    product.awaiting_photo_until = None
    product.awaiting_photo_color = None
    product.updated_at = now
    await session.commit()
    label = photo_button_label(product.title, product.variants, color)
    done = "Фото обновлено" if replaced else "Опубликовано"
    await telegram.send_message(chat_id, f"{done}: {label}")
    target = _list_target.get(user_id)
    edit_id = None
    family = _family_of(product)
    if target is not None and target[0] == chat_id:
        edit_id = target[1]
        family = target[2] or family
    await _paint_photo_menu(
        session,
        telegram,
        chat_id,
        family=family,
        edit_message_id=edit_id,
        user_id=user_id,
    )


async def _start_manual(
    session: AsyncSession, telegram: TelegramClient, chat_id: int, user_id: int | None
) -> None:
    if user_id is None:
        return
    draft = await session.get(ShopManualDraft, user_id)
    if draft is None:
        draft = ShopManualDraft(user_id=user_id, step="title", title="")
        session.add(draft)
    draft.step = "title"
    draft.title = ""
    draft.family = ""
    draft.price = None
    draft.updated_at = datetime.now(UTC)
    await session.commit()
    await telegram.send_message(chat_id, "Добавить товар. Напишите название одним сообщением.")


async def _on_manual_text(
    session: AsyncSession,
    telegram: TelegramClient,
    message: dict,
    message_text: str,
    settings: Settings,
) -> None:
    chat_id = _chat_id(message)
    user_id = _user_id(message)
    if chat_id is None or user_id is None:
        return
    if not await _can_add_photo(session, telegram, settings, chat_id, user_id):
        return
    draft = await session.get(ShopManualDraft, user_id)
    if draft is None:
        return
    if draft.step == "title":
        title = " ".join(message_text.split())
        if len(title) < 2 or len(title) > 80:
            await telegram.send_message(chat_id, "Название от 2 до 80 символов.")
            return
        draft.title = title
        draft.family = ""
        draft.step = "family"
        draft.updated_at = datetime.now(UTC)
        await session.commit()
        codes = list(
            (
                await session.scalars(
                    select(ShopProduct.family).where(ShopProduct.active.is_(True))
                )
            ).all()
        )
        await telegram.send_message(
            chat_id,
            f"Куда добавить «{title}»? Категория или отдельная кнопка.",
            reply_markup=manual_category_keyboard([str(code or "") for code in codes]),
        )
        return
    if draft.step == "family":
        await telegram.send_message(chat_id, "Нажмите категорию кнопкой.")
        return
    if draft.step == "price":
        price = parse_price(message_text.replace(" ", "").replace(",", "."))
        if price is None:
            await telegram.send_message(chat_id, "Не разобрал цену. Пример: 70000.")
            return
        draft.price = price
        draft.step = "photo"
        draft.updated_at = datetime.now(UTC)
        await session.commit()
        await telegram.send_message(chat_id, f"Жду фото для «{draft.title}». Пришлите одним сообщением.")


async def _choose_manual_family(
    session: AsyncSession,
    telegram: TelegramClient,
    chat_id: int,
    user_id: int | None,
    code: str,
) -> None:
    if user_id is None:
        return
    draft = await session.get(ShopManualDraft, user_id)
    if draft is None or draft.step != "family":
        await telegram.send_message(chat_id, "Сначала напишите название.")
        return
    draft.family = "" if code == "own" else code
    draft.step = "price"
    draft.updated_at = datetime.now(UTC)
    await session.commit()
    await telegram.send_message(chat_id, "Напишите цену в рублях, например 70000.")


async def _finish_manual(
    session: AsyncSession,
    telegram: TelegramClient,
    chat_id: int,
    user_id: int,
    file_id: str,
) -> bool:
    draft = await session.get(ShopManualDraft, user_id)
    if draft is None or draft.step != "photo" or draft.price is None or not draft.title:
        return False
    product = ShopProduct(
        product_key=f"manual:{uuid.uuid4().hex}",
        family=draft.family if draft.family in FAMILY_LABELS else "other",
        generation="",
        variant="",
        storage="",
        title=draft.title,
        price_min=draft.price,
        sku_keys=["manual"],
        variants=[
            {
                "sku_key": "manual",
                "color": "",
                "storage": "",
                "region": "",
                "sim": "",
                "title": draft.title,
                "price": format(draft.price, "f"),
                "label": "Базовая",
                "supplier_id": "",
                "supplier_name": "Вручную",
            }
        ],
        image_file_id=file_id,
        color_images={"": file_id},
        active=True,
        published=True,
    )
    session.add(product)
    await session.delete(draft)
    await session.commit()
    await telegram.send_message(chat_id, f"Товар добавлен: {product.title}")
    return True


async def _set_order_status(
    session: AsyncSession,
    telegram: TelegramClient,
    chat_id: int,
    order_id: int,
    action: str,
) -> None:
    order = await session.get(ShopOrder, order_id)
    if order is None:
        return
    order.status = "confirmed" if action == "ok" else "cancelled"
    await session.commit()
    if order.staff_message_id is None:
        return
    card = order_card(
        order_id=int(order.id),
        status=order.status,
        name=order.name,
        phone=order.phone,
        username=order.username,
        tg_id=int(order.tg_id),
        comment=order.comment,
        items=list(order.items or []),
        total=order.total,
    )
    await telegram.edit_message_text(
        chat_id,
        int(order.staff_message_id),
        card,
        reply_markup={"inline_keyboard": []},
    )
