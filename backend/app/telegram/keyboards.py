"""Inline keyboard helpers with strict callback_data protocol.

Callback payload format: ``namespace:action:arg:page``

* ``namespace`` — top-level menu area (e.g. ``admin``)
* ``action`` — operation identifier (e.g. ``sup_list``)
* ``arg`` — integer id or ``0`` when unused; string keys must be encoded via
  short aliases (callback_data max 64 bytes)
* ``page`` — non-negative integer for paginated lists

Telegram limits callback_data to 64 bytes, so we keep every part short and
never put free text in it. The parser is strict: any malformed payload is
rejected and ignored.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

_MAX_CB = 64


def _join(parts: list[str]) -> str:
    data = ":".join(parts)
    if len(data.encode("utf-8")) > _MAX_CB:
        raise ValueError(f"callback_data too long: {len(data.encode('utf-8'))} bytes")
    return data


# Действия каталога: arg может быть путём ``iphone~17~Pro Max``, не числом.
_PATH_ACTIONS = frozenset({"price_step", "req_step"})


class CallbackData(BaseModel):
    """Typed callback data extracted from Telegram inline button."""

    namespace: str = Field(..., pattern=r"^[a-z0-9_]{1,16}$")
    action: str = Field(..., pattern=r"^[a-z0-9_]{1,24}$")
    arg: int = Field(default=0)
    page: int = Field(default=0)
    path: str | None = None

    @field_validator("namespace", "action")
    @classmethod
    def _no_colons(cls, value: str) -> str:
        if ":" in value:
            raise ValueError("no colons allowed")
        return value

    def encode(self) -> str:
        return _join([self.namespace, self.action, str(self.arg), str(self.page)])

    @classmethod
    def decode(cls, raw: str | None) -> CallbackData | None:
        if raw is None:
            return None
        parts = raw.split(":")
        if len(parts) != 4:
            return None
        try:
            page = int(parts[3])
        except ValueError:
            return None
        arg_raw = parts[2]
        path: str | None = None
        if "~" in arg_raw or (parts[1] in _PATH_ACTIONS and not arg_raw.isdigit()):
            if ":" in arg_raw:
                return None
            path = arg_raw
            arg = 0
        else:
            try:
                arg = int(arg_raw)
            except ValueError:
                return None
        try:
            return cls(
                namespace=parts[0], action=parts[1], arg=arg, page=page, path=path
            )
        except ValidationError:
            return None


def button(text: str, *, cd: CallbackData) -> dict[str, Any]:
    """Single inline keyboard button."""
    return {"text": text, "callback_data": cd.encode()}


def url_button(text: str, url: str) -> dict[str, Any]:
    return {"text": text, "url": url}


def paginated_keyboard(
    items: list[tuple[str, CallbackData]],
    *,
    page: int,
    page_size: int = 8,
    nav_callback: CallbackData,
) -> list[list[dict[str, Any]]]:
    """Build rows of buttons with Prev/Next navigation appended.

    ``items`` is a list of ``(button_text, callback_data)`` tuples. Each button
    gets its own row (one-item rows) to keep long supplier names readable.
    """
    total = len(items)
    start = page * page_size
    end = start + page_size
    page_items = items[start:end]
    rows: list[list[dict[str, Any]]] = [[button(text, cd=cd)] for text, cd in page_items]

    nav_row: list[dict[str, Any]] = []
    if page > 0:
        nav_row.append(
            button(
                "◀ Назад",
                cd=nav_callback.model_copy(update={"page": page - 1}),
            )
        )
    if end < total:
        nav_row.append(
            button(
                "Вперед ▶",
                cd=nav_callback.model_copy(update={"page": page + 1}),
            )
        )
    if nav_row:
        rows.append(nav_row)
    return rows


def inline_keyboard(rows: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """Wrap rows into Telegram ``reply_markup`` object."""
    return {"inline_keyboard": rows}


def menu_button(text: str, action: str, arg: int = 0, page: int = 0) -> dict[str, Any]:
    return button(text, cd=CallbackData(namespace="admin", action=action, arg=arg, page=page))


def cancel_row(namespace: str) -> list[dict[str, Any]]:
    """Одна кнопка «Отмена»: callback ``namespace:dialog_cancel:0:0``."""
    return [button("Отмена", cd=CallbackData(namespace=namespace, action="dialog_cancel"))]


def catalog_keyboard(
    options: list[tuple[str, str]],
    *,
    page: int = 0,
    page_size: int = 8,
    page_data,
    back_data: str | None = None,
    home_data: str | None = None,
    extra: list[list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Кнопки уровня каталога. ``options`` — (текст, callback_data) уже уложенные в 64 байта."""
    start = max(page, 0) * page_size
    chunk = options[start : start + page_size]
    rows: list[list[dict[str, Any]]] = [
        [_catalog_button(label, data)] for label, data in chunk
    ]
    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(_catalog_button("◀", page_data(page - 1)))
    if start + page_size < len(options):
        nav.append(_catalog_button("Ещё", page_data(page + 1)))
    if nav:
        rows.append(nav)
    tail: list[dict[str, Any]] = []
    if back_data:
        tail.append(_catalog_button("Назад", back_data))
    if home_data:
        tail.append(_catalog_button("К категориям", home_data))
    if tail:
        rows.append(tail)
    if extra:
        rows.extend(extra)
    return inline_keyboard(rows)


def _catalog_button(text: str, data: str) -> dict[str, Any]:
    if len(data.encode("utf-8")) > _MAX_CB:
        raise ValueError(f"callback_data too long: {data}")
    label = (text or "—").strip()[:64] or "—"
    return {"text": label, "callback_data": data}


def reply_keyboard(rows: list[list[str]]) -> dict[str, Any]:
    """Persistent reply keyboard — always visible for predictable navigation."""
    return {
        "keyboard": [[{"text": label} for label in row] for row in rows],
        "resize_keyboard": True,
        "is_persistent": True,
        "one_time_keyboard": False,
    }
