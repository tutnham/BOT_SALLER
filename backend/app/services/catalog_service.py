"""Дерево прайса: категория → поколение → модель → память → цвет → страна и цена."""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PriceListItem
from app.parsers.product_normalizer import (
    family_code,
    fields_from_title,
    normalize_variant_label,
)
from app.services.markup_service import MARKUP_CATEGORIES
from app.telegram.keyboards import CallbackData, cancel_row, catalog_keyboard, inline_keyboard

_LEVELS = ("generation", "variant", "storage", "color")
_LEVEL_PROMPT = {
    "generation": "поколение",
    "variant": "модель",
    "storage": "память",
    "color": "цвет",
}
_VARIANT_RANK = {
    "Pro": 0,
    "Pro Max": 1,
    "Max": 2,
    "Plus": 3,
    "Air": 4,
    "Ultra": 5,
    "mini": 6,
    "SE": 7,
    "e": 8,
    "Duo": 9,
    "базовая": 10,
}
_FAMILY_LABEL = {code: label for _arg, label, code in MARKUP_CATEGORIES}
_BLANK = "базовая"


@dataclass(frozen=True)
class CatalogRow:
    item_id: int
    brand: str
    family: str
    generation: str
    variant: str
    storage: str
    color: str
    region: str
    sim: str
    title: str
    price: Decimal
    sku_key: str


@dataclass
class CatalogScreen:
    text: str
    markup: dict[str, Any] | None = None
    submit_id: int | None = None


def catalog_callback(
    namespace: str, action: str, path: str, page: int = 0
) -> tuple[str, str | None]:
    """Callback пути. Не влез в 64 байта — короткий токен, путь живёт в диалоге."""
    data = f"{namespace}:{action}:{path}:{page}"
    if ":" not in path and len(data.encode("utf-8")) <= 64:
        return data, None
    token = zlib.crc32(path.encode("utf-8")) & 0x7FFFFFFF or 1
    return f"{namespace}:{action}:{token}:{page}", str(token)


def encode_path(family: str, keys: list[str]) -> str:
    if not keys:
        return family
    return family + "~" + "~".join(_seg(key) for key in keys)


def decode_path(path: str) -> tuple[str, list[str]]:
    parts = path.split("~") if path else []
    if not parts:
        return "", []
    return parts[0], [_unseg(part) for part in parts[1:]]


async def resolve_catalog_token(
    session: AsyncSession, telegram_id: int, token: int
) -> str | None:
    if not token:
        return None
    from app.services import admin_service

    dialog = await admin_service.get_dialog(session, telegram_id)
    if dialog is None:
        return None
    tokens = (dialog.payload or {}).get("tokens") or {}
    if not isinstance(tokens, dict):
        return None
    found = tokens.get(str(token))
    return str(found) if found else None


async def remember_catalog_tokens(
    session: AsyncSession,
    telegram_id: int,
    tokens: dict[str, str],
    *,
    mode: str,
    group_chat_id: int | None = None,
) -> None:
    if not tokens and mode != "request":
        return
    from app.services import admin_service

    dialog = await admin_service.get_dialog(session, telegram_id)
    payload = dict((dialog.payload if dialog else None) or {})
    if group_chat_id:
        payload["group_chat_id"] = group_chat_id
    if tokens:
        merged = dict(payload.get("tokens") or {})
        merged.update(tokens)
        payload["tokens"] = merged
    state = "catalog_request" if mode == "request" else "catalog_browse"
    if dialog is not None and dialog.state == "catalog_request" and mode == "browse":
        state = "catalog_request"
    await admin_service.set_dialog(
        session, telegram_id=telegram_id, state=state, payload=payload
    )


def fields_from_price_row(row: dict[str, Any], title: str) -> dict[str, str]:
    parts = [
        str(row.get(key) or "").strip()
        for key in ("model", "storage", "color", "region", "sim")
    ]
    parts.append(title)
    fields = fields_from_title(" ".join(part for part in parts if part))
    for key in ("storage", "color", "region", "sim", "brand", "generation"):
        raw = str(row.get(key) or "").strip()
        if raw:
            fields[key] = raw
    if str(row.get("family") or "").strip():
        fields["family"] = family_code(str(row.get("family")))
    if str(row.get("variant") or "").strip():
        fields["variant"] = normalize_variant_label(str(row.get("variant")))
    if fields["family"] in {"iphone", "ipad", "macbook", "airpods", "apple_watch"}:
        fields["brand"] = "Apple"
    elif fields["family"] == "samsung":
        fields["brand"] = fields["brand"] or "Samsung"
    return fields


async def replace_draft_items(
    session: AsyncSession,
    draft_id: int,
    aggregated: list[dict[str, Any]],
    draft_items: list[dict[str, Any]],
) -> None:
    """Перезаписать строки каталога существующего черновика (пересборка дня)."""
    from sqlalchemy import delete

    await session.execute(delete(PriceListItem).where(PriceListItem.draft_id == draft_id))
    await insert_draft_items(session, draft_id, aggregated, draft_items)


async def insert_draft_items(
    session: AsyncSession,
    draft_id: int,
    aggregated: list[dict[str, Any]],
    draft_items: list[dict[str, Any]],
) -> None:
    """Строки каталога только для нового черновика. Повтор того же прайса сюда не приходит."""
    by_sku = {str(row.get("sku_key") or ""): row for row in aggregated}
    values: list[dict[str, Any]] = []
    for item in draft_items:
        sku = str(item.get("sku_key") or "")
        try:
            price = Decimal(str(item["our_price"]))
        except (KeyError, ValueError):
            continue
        fields = fields_from_price_row(by_sku.get(sku) or {}, str(item.get("title") or ""))
        values.append(
            {
                "draft_id": draft_id,
                "price": price,
                "currency": str(item.get("currency") or "RUB"),
                "sku_key": sku,
                "title": str(item.get("title") or ""),
                **fields,
            }
        )
    if not values:
        return
    await session.execute(
        insert(PriceListItem)
        .values(values)
        .on_conflict_do_nothing(constraint="uq_price_list_items_position")
    )
    await session.flush()


async def ensure_price_items(
    session: AsyncSession, draft_id: int, priced: list[dict[str, Any]]
) -> list[PriceListItem]:
    existing = list(
        (
            await session.scalars(
                select(PriceListItem)
                .where(PriceListItem.draft_id == draft_id)
                .order_by(PriceListItem.id.asc())
            )
        ).all()
    )
    if existing or not priced:
        return existing
    values: list[dict[str, Any]] = []
    for item in priced:
        try:
            price = Decimal(str(item["our_price"]))
        except (KeyError, ValueError):
            continue
        fields = fields_from_price_row(item, str(item.get("title") or ""))
        values.append(
            {
                "draft_id": draft_id,
                "price": price,
                "currency": str(item.get("currency") or "RUB"),
                "sku_key": str(item.get("sku_key") or ""),
                "title": str(item.get("title") or ""),
                **fields,
            }
        )
    if not values:
        return []
    await session.execute(
        insert(PriceListItem)
        .values(values)
        .on_conflict_do_nothing(constraint="uq_price_list_items_position")
    )
    await session.flush()
    return list(
        (
            await session.scalars(
                select(PriceListItem)
                .where(PriceListItem.draft_id == draft_id)
                .order_by(PriceListItem.id.asc())
            )
        ).all()
    )


def rows_of(items: list[PriceListItem]) -> list[CatalogRow]:
    return [
        CatalogRow(
            item_id=int(item.id),
            brand=item.brand or "",
            family=item.family or "other",
            generation=item.generation or "",
            variant=item.variant or "",
            storage=item.storage or "",
            color=item.color or "",
            region=item.region or "",
            sim=item.sim or "",
            title=item.title or "",
            price=Decimal(str(item.price)),
            sku_key=item.sku_key or "",
        )
        for item in items
    ]


def classify_path(
    rows: list[CatalogRow], path: str
) -> tuple[str, str | None, list[tuple[str, str]], list[CatalogRow], list[str]]:
    """``node`` или ``leaf``. Ключи уже выбранных уровней — последний список."""
    family, picks = decode_path(path)
    matched = [row for row in rows if row.family == family]
    if family == "other":
        return "leaf", None, [], matched, []
    consumed: list[str] = []
    index = 0
    for level in _LEVELS:
        options = _distinct(matched, level)
        if not options:
            continue
        if index >= len(picks):
            return "node", level, options, matched, consumed
        wanted = picks[index]
        consumed.append(wanted)
        matched = [row for row in matched if _slot(row, level) == wanted]
        index += 1
    return "leaf", None, [], matched, consumed


def source_text_for(row: CatalogRow) -> str:
    from app.services.price_service import format_sku_title

    return format_sku_title(
        model=_display_model(row),
        storage=row.storage or None,
        color=row.color or None,
        region=row.region or None,
        sim=row.sim or None,
    )


def leaf_label(row: CatalogRow) -> str:
    if row.family == "other":
        name = (row.title or row.brand or "Товар").strip() or "Товар"
        place = " ".join(part for part in (row.region, row.sim) if part)
        if place and place.casefold() not in name.casefold():
            return f"{name} ({place})"
        return name
    place = " ".join(part for part in (row.region, row.sim) if part)
    if place:
        return place
    return row.title or source_text_for(row)


def fit_price_label(name: str, price: str, *, limit: int = 64) -> str:
    """Подпись кнопки: цена всегда целиком, имя ужимается под лимит Telegram."""
    suffix = f" — {price}"
    label = (name or "Товар").strip() or "Товар"
    if len(label) + len(suffix) <= limit:
        return f"{label}{suffix}"
    room = limit - len(suffix) - 1
    if room < 1:
        return price[:limit]
    return f"{label[:room].rstrip()}…{suffix}"


def browse_price_line(row: CatalogRow, review: dict[str, Any] | None) -> str:
    """Строка «Собранных цен»: поставщик, закуп и цена с наценкой."""
    from app.services.price_service import format_rub_amount

    client = format_rub_amount(row.price)
    label = leaf_label(row)
    source = review or {}
    supplier = str(source.get("channel") or "").strip()
    purchase = source.get("purchase")
    if not supplier and purchase is None:
        return f"{label} — {client}"
    parts: list[str] = []
    if supplier:
        parts.append(supplier)
    if purchase is not None:
        parts.append(f"закуп {format_rub_amount(purchase)}")
    alt = str(source.get("alt_channel") or "").strip()
    alt_purchase = source.get("alt_purchase")
    if alt and alt != supplier and alt_purchase is not None:
        parts.append(f"дешевле: {format_rub_amount(alt_purchase)} — {alt}")
    parts.append(f"с наценкой {client}")
    return f"{label} — " + ", ".join(parts)


async def load_screen(
    session: AsyncSession,
    *,
    mode: str,
    namespace: str,
    path: str | None,
    page: int,
    actor_telegram_id: int | None,
    group_chat_id: int | None,
) -> CatalogScreen:
    from app.config import get_settings
    from app.services.markup_service import load_rules
    from app.services.price_service import (
        COLLECTED_PRICES_EMPTY,
        _latest_approved_for_browse,
        _publish_date_label,
        _rows_by_sku,
        collected_client_price,
    )

    loaded = await _latest_approved_for_browse(session)
    manual = _request_extra(namespace) if mode == "request" else None
    if loaded is None:
        return CatalogScreen(COLLECTED_PRICES_EMPTY, manual)
    draft, stale = loaded
    stamp = draft.approved_at or draft.generated_at
    date_label = _publish_date_label(stamp, get_settings().tz) if stamp else ""
    if stale:
        text = f"Прайс от {date_label} устарел. Клиенту этот прайс уже нельзя отдавать."
        return CatalogScreen(text, manual)
    raw_items = draft.items if isinstance(draft.items, list) else []
    review = draft.review_sources if isinstance(draft.review_sources, list) else []
    review_by_sku = _rows_by_sku(review)
    rules = await load_rules(session)
    default_markup = get_settings().default_markup
    priced: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        price = collected_client_price(
            item,
            review_by_sku.get(str(item.get("sku_key") or "")),
            rules,
            default_markup,
        )
        if price is None:
            continue
        priced.append({**item, "our_price": str(price)})
    stored = await ensure_price_items(session, int(draft.id), priced)
    rows = rows_of(stored)
    if not rows:
        return CatalogScreen(COLLECTED_PRICES_EMPTY, manual)
    if not path:
        return _root_screen(rows, namespace=namespace, mode=mode, date_label=date_label)
    kind, level, options, matched, consumed = classify_path(rows, path)
    if kind == "leaf" and mode == "request" and len(matched) == 1:
        row = matched[0]
        from app.services.price_service import format_rub_amount

        line = f"{leaf_label(row)} — {format_rub_amount(row.price)}"
        return CatalogScreen(line, None, submit_id=row.item_id)
    screen = _path_screen(
        rows,
        path=path,
        kind=kind,
        level=level,
        options=options,
        matched=matched,
        consumed=consumed,
        namespace=namespace,
        mode=mode,
        page=page,
        review_by_sku=review_by_sku,
    )
    if screen.tokens and actor_telegram_id is not None:
        await remember_catalog_tokens(
            session,
            actor_telegram_id,
            screen.tokens,
            mode=mode,
            group_chat_id=group_chat_id,
        )
    elif mode == "request" and actor_telegram_id is not None:
        await remember_catalog_tokens(
            session,
            actor_telegram_id,
            {},
            mode=mode,
            group_chat_id=group_chat_id,
        )
    return CatalogScreen(screen.text, screen.markup)


@dataclass
class _Built:
    text: str
    markup: dict[str, Any] | None
    tokens: dict[str, str]


def _root_screen(
    rows: list[CatalogRow], *, namespace: str, mode: str, date_label: str
) -> CatalogScreen:
    present = {row.family for row in rows}
    action = "req_cat" if mode == "request" else "price_cat"
    buttons: list[list[dict[str, Any]]] = []
    for arg, label, code in MARKUP_CATEGORIES:
        if code not in present:
            continue
        buttons.append(
            [
                {
                    "text": label,
                    "callback_data": CallbackData(
                        namespace=namespace, action=action, arg=arg
                    ).encode(),
                }
            ]
        )
    extra = _request_rows(namespace) if mode == "request" else []
    text = (
        "Выберите товар."
        if mode == "request"
        else f"Прайс от {date_label}. Выберите категорию."
    )
    return CatalogScreen(text, inline_keyboard([*buttons, *extra]) if buttons else _request_extra(namespace))


def _path_screen(
    rows: list[CatalogRow],
    *,
    path: str,
    kind: str,
    level: str | None,
    options: list[tuple[str, str]],
    matched: list[CatalogRow],
    consumed: list[str],
    namespace: str,
    mode: str,
    page: int,
    review_by_sku: dict[str, dict[str, Any]] | None = None,
) -> _Built:
    family, _picks = decode_path(path)
    action = "req_step" if mode == "request" else "price_step"
    home_action = "req_root" if mode == "request" else "collected_prices"
    home = CallbackData(namespace=namespace, action=home_action).encode()
    parent = encode_path(family, consumed[:-1]) if consumed else ""
    back_data = None
    tokens: dict[str, str] = {}
    if parent:
        back_data, token = catalog_callback(namespace, action, parent)
        if token:
            tokens[token] = parent
    crumb = _crumb(family, consumed)
    if kind == "node":
        button_rows: list[tuple[str, str]] = []
        for key, label in options:
            child = encode_path(family, [*consumed, key])
            data, token = catalog_callback(namespace, action, child)
            if token:
                tokens[token] = child
            if mode == "request" and level:
                branch = [row for row in matched if _slot(row, level) == key]
                label = _priced_option(label, branch)
            button_rows.append((label, data))

        def page_data(next_page: int) -> str:
            data, token = catalog_callback(namespace, action, path, next_page)
            if token:
                tokens[token] = path
            return data

        text = f"{crumb}\nВыберите {_LEVEL_PROMPT.get(level or '', 'параметр')}."
        markup = catalog_keyboard(
            button_rows,
            page=page,
            page_data=page_data,
            back_data=back_data,
            home_data=home,
            extra=_request_rows(namespace) if mode == "request" else None,
        )
        return _Built(text, markup, tokens)

    from app.services.price_service import format_rub_amount, paginate_collected_lines

    if mode == "request":
        button_rows = [
            (
                fit_price_label(leaf_label(row), format_rub_amount(row.price)),
                CallbackData(namespace=namespace, action="req_leaf", arg=row.item_id).encode(),
            )
            for row in _sorted_leaf(matched)
        ]

        def page_data(next_page: int) -> str:
            data, token = catalog_callback(namespace, action, path, next_page)
            if token:
                tokens[token] = path
            return data

        ordered = _sorted_leaf(matched)
        markup = catalog_keyboard(
            button_rows,
            page=page,
            page_data=page_data,
            back_data=back_data,
            home_data=home,
            extra=_request_rows(namespace),
        )
        start = max(page, 0) * 8
        visible = [
            f"{leaf_label(row)} — {format_rub_amount(row.price)}"
            for row in ordered[start : start + 8]
        ]
        body = f"{crumb}\n\n" + "\n".join(visible) if visible else crumb
    else:
        lines = [
            browse_price_line(row, (review_by_sku or {}).get(row.sku_key))
            for row in _sorted_leaf(matched)
        ]
        body, index, count = paginate_collected_lines(lines, page)

        def page_data(next_page: int) -> str:
            data, token = catalog_callback(namespace, action, path, next_page)
            if token:
                tokens[token] = path
            return data

        markup = catalog_keyboard(
            [],
            page=0,
            page_data=page_data,
            back_data=back_data,
            home_data=home,
        )
        if count > 1:
            nav: list[dict[str, Any]] = []
            if index > 0:
                nav.append({"text": "◀", "callback_data": page_data(index - 1)})
            if index + 1 < count:
                nav.append({"text": "Ещё", "callback_data": page_data(index + 1)})
            if nav:
                markup["inline_keyboard"].insert(0, nav)
        body = f"{crumb}\n\n{body}" if body else f"{crumb}\n\nВ этой ветке цен нет."
    return _Built(body[:4000], markup, tokens)


def _priced_option(label: str, rows: list[CatalogRow]) -> str:
    from app.services.price_service import format_rub_amount

    if not rows:
        return label
    prices = {row.price for row in rows}
    if len(prices) == 1:
        return fit_price_label(label, format_rub_amount(rows[0].price))
    return fit_price_label(label, f"от {format_rub_amount(min(prices))}")


def _request_rows(namespace: str) -> list[list[dict[str, Any]]]:
    return [
        [
            {
                "text": "Ввести вручную",
                "callback_data": CallbackData(
                    namespace=namespace, action="req_manual"
                ).encode(),
            }
        ],
        cancel_row(namespace),
    ]


def _request_extra(namespace: str) -> dict[str, Any]:
    return inline_keyboard(_request_rows(namespace))


def _crumb(family: str, consumed: list[str]) -> str:
    bits = [_FAMILY_LABEL.get(family, family or "Прайс")]
    bits.extend(_BLANK if not key else key for key in consumed)
    return " · ".join(bits)


def _display_model(row: CatalogRow) -> str:
    if row.family == "other":
        label = row.brand or "Товар"
    else:
        label = _FAMILY_LABEL.get(row.family, row.brand or "Товар")
    generation = row.generation or None
    variant = row.variant or None
    if row.family in {"macbook", "ipad", "airpods", "apple_watch"}:
        parts = [label, variant, generation]
    else:
        parts = [label, generation, variant]
    return " ".join(part for part in parts if part)


def _slot(row: CatalogRow, level: str) -> str:
    return str(getattr(row, level) or "")


def _distinct(rows: list[CatalogRow], level: str) -> list[tuple[str, str]]:
    seen: list[str] = []
    for row in rows:
        key = _slot(row, level)
        if key not in seen:
            seen.append(key)
    if not any(seen):
        return []
    options = [(key, key or _BLANK) for key in seen]
    return _sort_options(level, options)


def _sort_options(level: str, options: list[tuple[str, str]]) -> list[tuple[str, str]]:
    if level == "generation":
        return sorted(options, key=lambda item: _gen_key(item[0]))
    if level == "variant":
        return sorted(options, key=lambda item: (_VARIANT_RANK.get(item[1], 50), item[1].casefold()))
    if level == "storage":
        return sorted(options, key=lambda item: (-_gb(item[0]), item[0].casefold()))
    return sorted(options, key=lambda item: item[1].casefold())


def _gen_key(key: str) -> tuple:
    digits = re.sub(r"\D", "", key)
    if digits:
        return (0, -int(digits), key.casefold())
    return (1, 0, key.casefold())


def _gb(key: str) -> int:
    match = re.search(r"(\d+)", key)
    if not match:
        return 0
    number = int(match.group(1))
    if re.search(r"tb|тб", key, re.IGNORECASE):
        return number * 1024
    return number


def _sorted_leaf(rows: list[CatalogRow]) -> list[CatalogRow]:
    return sorted(rows, key=lambda row: (row.region.casefold(), row.sim.casefold(), row.item_id))


def _seg(key: str) -> str:
    if not key:
        return "-"
    cleaned = key.replace("~", " ").replace(":", " ").strip()
    return cleaned or "-"


def _unseg(part: str) -> str:
    return "" if part == "-" else part
