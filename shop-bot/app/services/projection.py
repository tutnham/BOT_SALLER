"""Группировка строк утверждённого прайса в карточки витрины.

Одна карточка — модель и цвет. Память, регион и SIM остаются вариантами с одной фотографией.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

FAMILY_LABELS = {
    "iphone": "iPhone",
    "ipad": "iPad",
    "apple_watch": "Apple Watch",
    "airpods": "AirPods",
    "macbook": "MacBook",
    "samsung": "Samsung",
    "other": "Прочее",
}

_MODEL_FIRST = frozenset({"macbook", "ipad", "airpods", "apple_watch"})


@dataclass(frozen=True)
class PriceRow:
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
    supplier_id: int | None = None
    supplier_name: str = ""


@dataclass(frozen=True)
class VariantDraft:
    sku_key: str
    color: str
    storage: str
    region: str
    sim: str
    title: str
    price: Decimal
    supplier_id: int | None = None
    supplier_name: str = ""

    def label(self) -> str:
        parts = [self.storage, self.region, self.sim]
        text = " ".join(part for part in parts if part).strip()
        return text or self.title or "Базовая"

    def as_dict(self) -> dict[str, str]:
        return {
            "sku_key": self.sku_key,
            "color": self.color,
            "storage": self.storage,
            "region": self.region,
            "sim": self.sim,
            "title": self.title,
            "price": format(self.price, "f"),
            "label": self.label(),
            "supplier_id": "" if self.supplier_id is None else str(self.supplier_id),
            "supplier_name": self.supplier_name,
        }


@dataclass(frozen=True)
class ProductDraft:
    product_key: str
    family: str
    generation: str
    variant: str
    storage: str
    title: str
    price_min: Decimal
    sku_keys: tuple[str, ...]
    variants: tuple[VariantDraft, ...]


def product_key(family: str, generation: str, variant: str, color: str) -> str:
    raw = "|".join((family, generation, variant, color))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def display_title(
    *,
    family: str,
    generation: str,
    variant: str,
    color: str,
    brand: str,
) -> str:
    if family == "other":
        label = brand or "Товар"
    else:
        label = FAMILY_LABELS.get(family, brand or "Товар")
    if family in _MODEL_FIRST:
        parts = [label, variant, generation, color]
    else:
        parts = [label, generation, variant, color]
    return " ".join(part for part in parts if part)


def parse_price(value: object) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if price <= 0:
        return None
    return price.quantize(Decimal("0.01"))


def _variant_sku(row: PriceRow, seen: set[str]) -> str:
    base = row.sku_key.strip() or f"pos:{row.color}|{row.region}|{row.sim}"
    sku = base
    index = 2
    while sku in seen:
        sku = f"{base}#{index}"
        index += 1
    seen.add(sku)
    return sku


def group_rows(rows: list[PriceRow]) -> list[ProductDraft]:
    buckets: dict[str, list[PriceRow]] = {}
    for row in rows:
        key = product_key(row.family, row.generation, row.variant, row.color)
        buckets.setdefault(key, []).append(row)
    drafts: list[ProductDraft] = []
    for key, grouped in buckets.items():
        sample = grouped[0]
        seen: set[str] = set()
        variants = tuple(
            VariantDraft(
                sku_key=_variant_sku(row, seen),
                color=row.color,
                storage=row.storage,
                region=row.region,
                sim=row.sim,
                title=row.title,
                price=row.price,
                supplier_id=row.supplier_id,
                supplier_name=row.supplier_name,
            )
            for row in sorted(grouped, key=lambda item: (item.storage, item.region, item.sim, item.sku_key))
        )
        storages = tuple(dict.fromkeys(item.storage for item in variants if item.storage))
        drafts.append(
            ProductDraft(
                product_key=key,
                family=sample.family,
                generation=sample.generation,
                variant=sample.variant,
                storage=storages[0] if len(storages) == 1 else "",
                title=display_title(
                    family=sample.family,
                    generation=sample.generation,
                    variant=sample.variant,
                    color=sample.color,
                    brand=sample.brand,
                ),
                price_min=min(item.price for item in variants),
                sku_keys=tuple(item.sku_key for item in variants),
                variants=variants,
            )
        )
    drafts.sort(key=lambda item: (item.family, item.title))
    return drafts


def _supplier_id(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    return None


def rows_from_records(
    records: list[dict[str, object]],
    sources: dict[str, tuple[int | None, str]] | None = None,
) -> list[PriceRow]:
    rows: list[PriceRow] = []
    for record in records:
        price = parse_price(record.get("price"))
        if price is None:
            continue
        sku_key = str(record.get("sku_key") or "").strip()
        supplier_id, supplier_name = (None, "")
        if sources is not None:
            supplier_id, supplier_name = sources.get(sku_key, (None, ""))
        rows.append(
            PriceRow(
                brand=str(record.get("brand") or "").strip(),
                family=str(record.get("family") or "").strip(),
                generation=str(record.get("generation") or "").strip(),
                variant=str(record.get("variant") or "").strip(),
                storage=str(record.get("storage") or "").strip(),
                color=str(record.get("color") or "").strip(),
                region=str(record.get("region") or "").strip(),
                sim=str(record.get("sim") or "").strip(),
                title=str(record.get("title") or "").strip(),
                price=price,
                sku_key=sku_key,
                supplier_id=supplier_id,
                supplier_name=supplier_name,
            )
        )
    return rows
