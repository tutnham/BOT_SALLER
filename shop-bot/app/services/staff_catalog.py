"""Правка витрины сотрудником. Цены карточек из прайса не меняем."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ShopProduct
from app.services.photos import apply_shared_photo, image_map, photo_match_key, variant_colors
from app.services.projection import FAMILY_LABELS, parse_price
from app.services.showcase import refresh_published


class StaffError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def is_manual(row: ShopProduct) -> bool:
    return str(row.product_key).startswith("manual:")


def _clean_title(raw: str) -> str:
    title = " ".join((raw or "").split())
    if len(title) < 2 or len(title) > 80:
        raise StaffError("bad_title")
    return title


def _family_code(raw: str) -> str:
    code = (raw or "").strip()
    if code in {"", "own"}:
        return "other"
    if code in FAMILY_LABELS:
        return code
    raise StaffError("bad_family")


def _manual_variant(title: str, price: Decimal) -> dict[str, str]:
    return {
        "sku_key": "manual",
        "color": "",
        "storage": "",
        "region": "",
        "sim": "",
        "title": title,
        "price": format(price, "f"),
        "label": "Базовая",
        "supplier_id": "",
        "supplier_name": "Вручную",
    }


async def create_manual(
    session: AsyncSession,
    *,
    title: str,
    family: str,
    price_raw: str,
) -> ShopProduct:
    clean_title = _clean_title(title)
    price = parse_price(str(price_raw).replace(" ", "").replace(",", "."))
    if price is None:
        raise StaffError("bad_price")
    row = ShopProduct(
        product_key=f"manual:{uuid.uuid4().hex}",
        family=_family_code(family),
        generation="",
        variant="",
        storage="",
        title=clean_title,
        price_min=price,
        sku_keys=["manual"],
        variants=[_manual_variant(clean_title, price)],
        color_images={},
        active=True,
        published=False,
        staff_hidden=False,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def patch_product(
    session: AsyncSession,
    row: ShopProduct,
    *,
    title: str | None = None,
    family: str | None = None,
    price_raw: str | None = None,
    hidden: bool | None = None,
) -> ShopProduct:
    wants_edit = title is not None or family is not None or price_raw is not None
    if wants_edit and not is_manual(row):
        raise StaffError("price_locked")
    if title is not None:
        row.title = _clean_title(title)
    if family is not None:
        row.family = _family_code(family)
    if price_raw is not None:
        price = parse_price(str(price_raw).replace(" ", "").replace(",", "."))
        if price is None:
            raise StaffError("bad_price")
        row.price_min = price
        variants = list(row.variants) if isinstance(row.variants, list) else []
        if variants and isinstance(variants[0], dict):
            first = dict(variants[0])
            first["price"] = format(price, "f")
            first["title"] = row.title
            variants[0] = first
            row.variants = variants
        elif not variants:
            row.variants = [_manual_variant(row.title, price)]
    if hidden is not None:
        row.staff_hidden = hidden
    if is_manual(row) and (title is not None or price_raw is not None):
        price = row.price_min if isinstance(row.price_min, Decimal) else Decimal(str(row.price_min))
        row.variants = [_manual_variant(row.title, price)]
        row.price_min = price
    refresh_published(row)
    row.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(row)
    return row


async def set_product_photo(
    session: AsyncSession,
    row: ShopProduct,
    *,
    file_key: str,
    color: str,
    active_rows: list[ShopProduct],
) -> ShopProduct:
    if is_manual(row):
        images = dict(image_map(row))
        images[color] = file_key
        row.color_images = images
        row.image_file_id = file_key
        refresh_published(row)
    else:
        key = photo_match_key(row.title, row.variants, color)
        apply_shared_photo(active_rows, key=key, file_id=file_key, overwrite=True)
        for item in active_rows:
            refresh_published(item)
    row.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(row)
    return row


def staff_colors(row: ShopProduct) -> list[str]:
    return variant_colors(row.variants) or [""]
