"""Кнопки «нет фото» и разбор callback. Текст кнопки короткий, callback влезает в 64 байта."""

from __future__ import annotations

from datetime import datetime, timedelta

from app.services.projection import FAMILY_LABELS

PAGE_SIZE = 8


def button_title(title: str) -> str:
    label = title.strip() or "Позиция"
    if len(label) <= 40:
        return label
    return label[:39] + "…"


def _family_code(code: str) -> str:
    return code if code in FAMILY_LABELS else "other"


def ordered_families(codes: list[str]) -> list[str]:
    present = {_family_code(code) for code in codes}
    ordered = [code for code in FAMILY_LABELS if code in present]
    return ordered


def category_keyboard(codes: list[str]) -> tuple[str, dict[str, list[list[dict[str, str]]]]]:
    families = ordered_families(codes)
    rows = [
        [{"text": FAMILY_LABELS[code], "callback_data": f"imgc:{code}"}]
        for code in families
    ]
    text = "Нет фото. Выберите категорию." if families else "У всех карточек есть фото."
    return text, {"inline_keyboard": rows}


def product_keyboard(
    products: list[tuple[int, str]], family: str, page: int
) -> tuple[str, dict[str, list[list[dict[str, str]]]]]:
    code = _family_code(family)
    total_pages = max(1, (len(products) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), total_pages - 1)
    chunk = products[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows: list[list[dict[str, str]]] = [
        [{"text": button_title(title), "callback_data": f"img:{product_id}:{page}"}]
        for product_id, title in chunk
    ]
    nav: list[dict[str, str]] = []
    if page > 0:
        nav.append({"text": "◀ Назад", "callback_data": f"imgp:{code}:{page - 1}"})
    if page + 1 < total_pages:
        nav.append({"text": "Вперед ▶", "callback_data": f"imgp:{code}:{page + 1}"})
    if nav:
        rows.append(nav)
    rows.append([{"text": "Назад", "callback_data": "imgb"}])
    label = FAMILY_LABELS[code]
    text = f"Нет фото: {label}. Выберите позицию."
    if total_pages > 1:
        text += f"\nСтраница {page + 1} из {total_pages}."
    return text, {"inline_keyboard": rows}


def photo_keyboard(
    products: list[tuple[int, str]], page: int
) -> tuple[str, dict[str, list[list[dict[str, str]]]]]:
    return product_keyboard(products, "other", page)


def _family_token(value: str) -> bool:
    return bool(value) and value.replace("_", "").isalnum()


def parse_callback(data: str) -> tuple[str, ...] | None:
    parts = (data or "").split(":")
    if len(parts) == 2 and parts[0] == "imgc" and _family_token(parts[1]):
        return ("cat", parts[1])
    if parts == ["imgb"]:
        return ("back",)
    if len(parts) == 3 and parts[0] == "imgp" and _family_token(parts[1]) and parts[2].isdigit():
        return ("page", parts[1], parts[2])
    if len(parts) == 3 and parts[0] == "img" and parts[1].isdigit() and parts[2].isdigit():
        return ("img", parts[1], parts[2])
    if len(parts) == 2 and parts[0] == "imgpage" and parts[1].isdigit():
        return ("page", "other", parts[1])
    if len(parts) == 3 and parts[0] == "ord" and parts[1] in {"ok", "no", "retry"} and parts[2].isdigit():
        return ("ord", parts[1], parts[2])
    return None


def needs_photo_request(
    *,
    active: bool,
    image_file_id: str | None,
    image_requested_at: datetime | None,
    now: datetime,
    cooldown: timedelta,
) -> bool:
    if not active or image_file_id:
        return False
    if image_requested_at is None:
        return True
    return now - image_requested_at >= cooldown


def largest_file_id(photo: list[dict[str, object]]) -> str | None:
    if not photo:
        return None

    def size(item: dict[str, object]) -> int:
        raw = item.get("file_size")
        return int(raw) if isinstance(raw, int) else 0

    best = max(photo, key=size)
    file_id = best.get("file_id")
    return str(file_id) if file_id else None
