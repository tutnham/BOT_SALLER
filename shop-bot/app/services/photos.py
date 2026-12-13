"""Кнопки «нет фото» и разбор callback. Текст кнопки короткий, callback влезает в 64 байта."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.services.projection import FAMILY_LABELS

PAGE_SIZE = 8


def button_title(title: str) -> str:
    label = title.strip() or "Позиция"
    if len(label) <= 40:
        return label
    return label[:39] + "…"


def button_label(title: str, variants: object) -> str:
    colors: list[str] = []
    if isinstance(variants, list):
        for item in variants:
            if not isinstance(item, dict):
                continue
            color = str(item.get("color") or "").strip()
            if color and color not in colors:
                colors.append(color)
    base = title.strip() or "Позиция"
    missing = [color for color in colors if color.casefold() not in base.casefold()]
    if missing:
        base = f"{', '.join(missing)} · {base}"
    return button_title(base)


_MEMORY_RE = re.compile(
    r"(?i)(?<!\w)(?:32|64|128|256|512|1024|2048)(?:\s*(?:gb|гб))?|(?<!\w)\d+\s*(?:tb|тб)(?!\w)"
)


def _without_storage(title: str, variants: object) -> str:
    clean = _MEMORY_RE.sub(" ", title)
    if isinstance(variants, list):
        for item in variants:
            if not isinstance(item, dict):
                continue
            storage = str(item.get("storage") or "").strip()
            if storage:
                clean = re.sub(rf"(?i)(?<!\w){re.escape(storage)}(?!\w)", " ", clean)
    return " ".join(clean.split())


def photo_button_label(title: str, variants: object, color: str) -> str:
    return button_label(_without_storage(title, variants), [{"color": color}] if color else [])


def variant_colors(variants: object) -> list[str]:
    colors: list[str] = []
    if not isinstance(variants, list):
        return colors
    for item in variants:
        if not isinstance(item, dict):
            continue
        color = str(item.get("color") or "")
        if color not in colors:
            colors.append(color)
    return colors


def image_map(row: object) -> dict[str, str]:
    raw = getattr(row, "color_images", None)
    images = {str(key): str(value) for key, value in raw.items() if value} if isinstance(raw, dict) else {}
    file_id = getattr(row, "image_file_id", None)
    if file_id and not images:
        colors = variant_colors(getattr(row, "variants", None))
        images[colors[0] if len(colors) == 1 else ""] = str(file_id)
    return images


def color_at(variants: object, index: int) -> str:
    colors = variant_colors(variants)
    if not colors:
        return ""
    if index < 0 or index >= len(colors):
        return colors[0]
    return colors[index]


def photo_slots(row: object, *, filled: bool) -> list[tuple[int, str]]:
    images = image_map(row)
    colors = variant_colors(getattr(row, "variants", None)) or [""]
    title = str(getattr(row, "title", "") or "")
    slots: list[tuple[int, str]] = []
    for index, color in enumerate(colors):
        has_photo = bool(images.get(color))
        if has_photo != filled:
            continue
        slots.append((index, photo_button_label(title, getattr(row, "variants", None), color)))
    return slots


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
    rows.append([{"text": "Изменить фото", "callback_data": "imge"}])
    rows.append([{"text": "Добавить товар", "callback_data": "addp"}])
    return text, {"inline_keyboard": rows}


def edit_category_keyboard(codes: list[str]) -> tuple[str, dict[str, list[list[dict[str, str]]]]]:
    families = ordered_families(codes)
    rows = [
        [{"text": FAMILY_LABELS[code], "callback_data": f"imge:{code}"}]
        for code in families
    ]
    rows.append([{"text": "Назад", "callback_data": "imgb"}])
    text = "Изменить фото. Выберите категорию." if families else "Пока нечего менять."
    return text, {"inline_keyboard": rows}


def product_keyboard(
    products: list[tuple[int, str] | tuple[int, str, int]],
    family: str,
    page: int,
    *,
    replace: bool = False,
) -> tuple[str, dict[str, list[list[dict[str, str]]]]]:
    code = _family_code(family)
    total_pages = max(1, (len(products) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), total_pages - 1)
    chunk = products[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    prefix = "imgr" if replace else "img"
    nav_prefix = "imgep" if replace else "imgp"
    back_data = "imge" if replace else "imgb"
    rows: list[list[dict[str, str]]] = []
    for item in chunk:
        color_index = int(item[2]) if len(item) > 2 else 0
        product_id, title = int(item[0]), str(item[1])
        rows.append(
            [
                {
                    "text": button_title(title),
                    "callback_data": f"{prefix}:{product_id}:{color_index}:{page}",
                }
            ]
        )
    nav: list[dict[str, str]] = []
    if page > 0:
        nav.append({"text": "◀ Назад", "callback_data": f"{nav_prefix}:{code}:{page - 1}"})
    if page + 1 < total_pages:
        nav.append({"text": "Вперед ▶", "callback_data": f"{nav_prefix}:{code}:{page + 1}"})
    if nav:
        rows.append(nav)
    rows.append([{"text": "Назад", "callback_data": back_data}])
    label = FAMILY_LABELS[code]
    text = f"Изменить фото: {label}. Выберите позицию." if replace else f"Нет фото: {label}. Выберите позицию."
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
    if parts == ["addp"]:
        return ("add",)
    if parts == ["imge"]:
        return ("edit",)
    if len(parts) == 2 and parts[0] == "imge" and _family_token(parts[1]):
        return ("editcat", parts[1])
    if parts == ["imgb"]:
        return ("back",)
    if len(parts) == 3 and parts[0] == "imgp" and _family_token(parts[1]) and parts[2].isdigit():
        return ("page", parts[1], parts[2])
    if len(parts) == 3 and parts[0] == "imgep" and _family_token(parts[1]) and parts[2].isdigit():
        return ("editpage", parts[1], parts[2])
    if len(parts) == 4 and parts[0] == "img" and parts[1].isdigit() and parts[2].isdigit() and parts[3].isdigit():
        return ("img", parts[1], parts[2], parts[3])
    if len(parts) == 3 and parts[0] == "img" and parts[1].isdigit() and parts[2].isdigit():
        return ("img", parts[1], "0", parts[2])
    if len(parts) == 4 and parts[0] == "imgr" and parts[1].isdigit() and parts[2].isdigit() and parts[3].isdigit():
        return ("replace", parts[1], parts[2], parts[3])
    if len(parts) == 3 and parts[0] == "imgr" and parts[1].isdigit() and parts[2].isdigit():
        return ("replace", parts[1], "0", parts[2])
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
