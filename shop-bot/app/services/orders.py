"""Заказ считает цены по вариантам витрины. Сумму клиента не берём."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.services.money import format_rub
from app.services.projection import parse_price

_PHONE_RE = re.compile(r"\d")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class OrderError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OrderLineIn:
    product_id: int
    sku_key: str
    qty: int


@dataclass(frozen=True)
class PricedLine:
    product_id: int
    sku_key: str
    title: str
    label: str
    qty: int
    price: Decimal
    supplier_id: str = ""
    supplier_name: str = ""

    def as_dict(self) -> dict[str, object]:
        line_total = (self.price * self.qty).quantize(Decimal("0.01"))
        return {
            "product_id": self.product_id,
            "sku_key": self.sku_key,
            "title": self.title,
            "label": self.label,
            "qty": self.qty,
            "price": format(self.price, "f"),
            "line_total": format(line_total, "f"),
            "supplier_id": self.supplier_id,
            "supplier_name": self.supplier_name,
        }


@dataclass(frozen=True)
class PricedOrder:
    lines: tuple[PricedLine, ...]
    total: Decimal


def normalize_phone(raw: str) -> str:
    digits = "".join(_PHONE_RE.findall(raw or ""))
    if len(digits) < 10 or len(digits) > 15:
        raise OrderError("bad_phone")
    return f"+{digits}"


def normalize_name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if len(name) < 2 or len(name) > 80:
        raise OrderError("bad_name")
    return name


def normalize_comment(raw: str) -> str:
    comment = " ".join((raw or "").split())
    if len(comment) > 500:
        raise OrderError("bad_comment")
    return comment


def check_idempotency_key(key: str) -> str:
    if not _KEY_RE.fullmatch(key or ""):
        raise OrderError("bad_idempotency_key")
    return key


def price_lines(
    requested: list[OrderLineIn],
    *,
    products: dict[int, tuple[bool, bool, str, list[dict[str, object]]]],
) -> PricedOrder:
    """``products`` — id → active, published, title, variants витрины."""
    if not requested or len(requested) > 20:
        raise OrderError("bad_items")
    lines: list[PricedLine] = []
    for line in requested:
        if line.qty < 1 or line.qty > 20:
            raise OrderError("bad_qty")
        stored = products.get(line.product_id)
        if stored is None:
            raise OrderError("unknown_product")
        active, published, title, variants = stored
        if not active or not published:
            raise OrderError("unavailable")
        variant = next(
            (
                item
                for item in variants
                if isinstance(item, dict) and item.get("sku_key") == line.sku_key
            ),
            None,
        )
        price = parse_price(variant.get("price")) if variant is not None else None
        if variant is None or price is None:
            raise OrderError("price_changed")
        label = str(variant.get("label") or "")
        color = str(variant.get("color") or "").strip()
        if color and color.casefold() not in label.casefold():
            label = f"{color} {label}".strip()
        lines.append(
            PricedLine(
                product_id=line.product_id,
                sku_key=line.sku_key,
                title=title,
                label=label,
                qty=line.qty,
                price=price,
                supplier_id=str(variant.get("supplier_id") or ""),
                supplier_name=str(variant.get("supplier_name") or ""),
            )
        )
    total = sum((line.price * line.qty for line in lines), Decimal("0")).quantize(Decimal("0.01"))
    return PricedOrder(lines=tuple(lines), total=total)


def order_card(
    *,
    order_id: int,
    status: str,
    name: str,
    phone: str,
    username: str | None,
    tg_id: int,
    comment: str,
    items: list[dict[str, object]],
    total: Decimal,
    for_customer: bool = False,
) -> str:
    status_label = {"new": "Новый заказ", "confirmed": "Заказ принят", "cancelled": "Заказ отменён"}.get(
        status, status
    )
    bits = [f"{status_label} #{order_id}", ""]
    for item in items:
        qty = int(item["qty"])
        price = Decimal(str(item["price"]))
        label = str(item.get("label") or "")
        title = str(item.get("title") or "Товар")
        name_line = f"{title} ({label})" if label else title
        bits.append(f"• {name_line} × {qty} — {format_rub(price * qty)}")
        if for_customer:
            continue
        supplier_name = str(item.get("supplier_name") or "").strip()
        supplier_id = str(item.get("supplier_id") or "").strip()
        if supplier_name or supplier_id:
            who = supplier_name or "без имени"
            ident = f" #{supplier_id}" if supplier_id else ""
            bits.append(f"  Поставщик: {who}{ident}")
        else:
            bits.append("  Поставщик: не записан")
    bits.extend(["", f"Итого: {format_rub(total)}", f"Клиент: {name}"])
    if username:
        bits.append(f"Telegram: @{username}")
    if not for_customer:
        bits.append(f"id: {tg_id}")
    bits.append(f"Телефон: {phone}")
    if comment:
        bits.append(f"Комментарий: {comment}")
    return "\n".join(bits)


def retry_keyboard(order_id: int) -> dict[str, list[list[dict[str, str]]]]:
    return {
        "inline_keyboard": [
            [{"text": "Отправить снова", "callback_data": f"ord:retry:{order_id}"}]
        ]
    }


def status_keyboard(order_id: int) -> dict[str, list[list[dict[str, str]]]]:
    return {
        "inline_keyboard": [
            [
                {"text": "Принят", "callback_data": f"ord:ok:{order_id}"},
                {"text": "Отменён", "callback_data": f"ord:no:{order_id}"},
            ]
        ]
    }
