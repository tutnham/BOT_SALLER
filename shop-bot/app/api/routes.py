"""Каталог публичный. Заказ только с проверенным initData."""

from __future__ import annotations

import asyncio
import hashlib
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import InitData, require_init_data
from app.config import get_settings
from app.db.models import ShopProduct
from app.db.session import get_db
from app.api.rate_limit import allow_order
from app.services.order_flow import place_order
from app.services.local_media import is_local_key, local_path, sniff_media_type
from app.services.photos import image_map
from app.services.orders import OrderError, OrderLineIn
from app.services.projection import FAMILY_LABELS
from app.services.showcase import on_showcase
from app.telegram.client import TelegramClient, TelegramSendError

router = APIRouter(prefix="/api")


class ItemIn(BaseModel):
    product_id: int = Field(gt=0)
    sku_key: str = Field(min_length=1, max_length=200)
    qty: int = Field(ge=1, le=20)


class OrderIn(BaseModel):
    idempotency_key: str
    name: str
    phone: str
    comment: str = ""
    items: list[ItemIn] = Field(min_length=1, max_length=20)


def _money(value: object) -> str:
    return format(Decimal(str(value)).quantize(Decimal("0.01")), "f")


def _image_url(row: ShopProduct, *, color: str = "", file_id: str | None = None) -> str:
    chosen = file_id or row.image_file_id or ""
    url = f"/api/media/{int(row.id)}.jpg"
    if not chosen:
        return url
    stamp = hashlib.sha256(chosen.encode("utf-8")).hexdigest()[:8]
    if color:
        return f"{url}?c={quote(color)}&v={stamp}"
    return f"{url}?v={stamp}"


def _cover(row: ShopProduct) -> tuple[str, str] | None:
    images = image_map(row)
    if images:
        color = next(iter(images))
        return color, images[color]
    if row.image_file_id:
        return "", row.image_file_id
    return None


def catalog_family(row: ShopProduct) -> str:
    """Ручной товар без категории — кнопка с названием. Выбранная категория остаётся своей."""
    stored = (row.family or "").strip()
    if str(row.product_key).startswith("manual:") and stored in {"", "other"}:
        title = (row.title or "").strip()
        if title:
            return title
    return stored


def _catalog_row(row: ShopProduct) -> dict[str, object]:
    variants = row.variants if isinstance(row.variants, list) else []
    return {
        "id": int(row.id),
        "title": row.title,
        "family": catalog_family(row),
        "image_url": _image_url(row, color=cover[0], file_id=cover[1]) if (cover := _cover(row)) else _image_url(row),
        "price_min": _money(row.price_min),
        "variant_count": len(variants),
    }


def get_telegram_client(request: Request) -> TelegramClient:
    client = getattr(request.app.state, "telegram", None)
    if client is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="telegram_unavailable")
    return client


def _catalog_family_sql(family: str):
    from sqlalchemy import and_, or_

    manual_title = and_(
        ShopProduct.product_key.like("manual:%"),
        ShopProduct.family.in_(("", "other")),
        ShopProduct.title == family,
    )
    return or_(ShopProduct.family == family, manual_title)


def _showcase_filter():
    return (
        ShopProduct.active.is_(True),
        ShopProduct.published.is_(True),
        ShopProduct.staff_hidden.is_(False),
    )


def _family_label(code: str) -> str:
    return FAMILY_LABELS.get(code, code)


def _family_tiles(rows: list[ShopProduct]) -> list[dict[str, object]]:
    tiles: dict[str, dict[str, object]] = {}
    for row in rows:
        code = catalog_family(row)
        if not code or code in tiles:
            continue
        cover = _cover(row)
        tiles[code] = {
            "code": code,
            "label": _family_label(code),
            "image_url": (
                _image_url(row, color=cover[0], file_id=cover[1]) if cover else _image_url(row)
            ),
        }
    known = [code for code in FAMILY_LABELS if code in tiles]
    extra = sorted(code for code in tiles if code not in FAMILY_LABELS)
    return [tiles[code] for code in [*known, *extra]]


@router.get("/catalog")
async def catalog(
    family: str | None = None,
    session: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    base = (
        select(ShopProduct)
        .where(*_showcase_filter())
        .order_by(ShopProduct.family.asc(), ShopProduct.title.asc())
    )
    all_for_families = list((await session.scalars(base)).all())
    families = _family_tiles(all_for_families)
    if family:
        rows = list(
            (await session.scalars(base.where(_catalog_family_sql(family)))).all()
        )
        return {
            "families": families,
            "items": [_catalog_row(row) for row in rows],
        }
    return {"families": families, "items": []}


@router.get("/products/{product_id}")
async def product_detail(product_id: int, session: AsyncSession = Depends(get_db)) -> dict[str, object]:
    row = await session.get(ShopProduct, product_id)
    if row is None or not on_showcase(row):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not_found")
    variants = row.variants if isinstance(row.variants, list) else []
    images = image_map(row)
    return {
        **_catalog_row(row),
        "variants": [_public_variant(item) for item in variants],
        "images": [
            {"color": color, "image_url": _image_url(row, color=color, file_id=file_id)}
            for color, file_id in images.items()
        ],
    }


_PUBLIC_VARIANT_KEYS = ("sku_key", "color", "storage", "region", "sim", "title", "price", "label")


def _public_variant(item: object) -> dict[str, object]:
    if not isinstance(item, dict):
        return {}
    return {key: item[key] for key in _PUBLIC_VARIANT_KEYS if key in item}


@router.post("/orders")
async def create_order(
    body: OrderIn,
    identity: InitData = Depends(require_init_data),
    session: AsyncSession = Depends(get_db),
    telegram: TelegramClient = Depends(get_telegram_client),
) -> dict[str, object]:
    if not allow_order(identity.tg_id):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="rate_limited")
    settings = get_settings()
    try:
        order, created = await place_order(
            session,
            telegram,
            identity=identity,
            idempotency_key=body.idempotency_key,
            name=body.name,
            phone=body.phone,
            comment=body.comment,
            lines=[
                OrderLineIn(product_id=item.product_id, sku_key=item.sku_key, qty=item.qty)
                for item in body.items
            ],
            staff_chat_id=settings.shop_staff_chat_id,
            owners_chat_id=settings.shop_owners_chat_id,
        )
    except OrderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.code) from exc
    return {
        "id": int(order.id),
        "status": order.status,
        "total": _money(order.total),
        "created": created,
    }


def _media_path(product_id: int, file_id: str) -> Path:
    if is_local_key(file_id):
        return local_path(file_id)
    digest = hashlib.sha256(file_id.encode("utf-8")).hexdigest()[:16]
    directory = Path(get_settings().media_dir)
    directory.mkdir(parents=True, exist_ok=True)
    shared = directory / f"{digest}.jpg"
    legacy = directory / f"{product_id}-{digest}.jpg"
    if shared.is_file() or not legacy.is_file():
        return shared
    return legacy


@router.get("/media/{product_id}.jpg")
async def media(
    product_id: int,
    c: str | None = None,
    session: AsyncSession = Depends(get_db),
    telegram: TelegramClient = Depends(get_telegram_client),
) -> FileResponse:
    row = await session.get(ShopProduct, product_id)
    images = image_map(row) if row is not None else {}
    file_id = images.get(c) if c is not None else None
    if not file_id and row is not None and c in (None, ""):
        file_id = row.image_file_id
    if row is None or not on_showcase(row) or not file_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not_found")
    path = await asyncio.to_thread(_media_path, product_id, file_id)
    if not await asyncio.to_thread(path.is_file):
        if is_local_key(file_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="media_unavailable")
        try:
            file_path = await telegram.get_file_path(file_id)
            payload = await telegram.download_file(file_path)
        except TelegramSendError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="media_unavailable") from exc
        await asyncio.to_thread(path.write_bytes, payload)
    media_type = "image/jpeg"
    if is_local_key(file_id) and await asyncio.to_thread(path.is_file):
        payload = await asyncio.to_thread(path.read_bytes)
        media_type = sniff_media_type(payload) or "image/jpeg"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})
