"""Правка витрины. Роль проверяет сервер по initData, не клиент."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import InitData, require_init_data
from app.api.rate_limit import allow_staff_write
from app.api.routes import _catalog_row, _money, get_telegram_client
from app.config import get_settings
from app.db.models import ShopProduct
from app.db.session import get_db
from app.services.access import is_staff
from app.services.local_media import PhotoError, save_local_photo
from app.services.photos import image_map
from app.services.staff_catalog import (
    StaffError,
    create_manual,
    is_manual,
    patch_product,
    set_product_photo,
    staff_colors,
)
from app.telegram.client import TelegramClient

router = APIRouter(prefix="/api/staff")


class ManualIn(BaseModel):
    title: str = Field(min_length=2, max_length=80)
    family: str = "own"
    price: str


class PatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=80)
    family: str | None = None
    price: str | None = None
    hidden: bool | None = None


async def require_staff(
    request: Request,
    identity: InitData = Depends(require_init_data),
    session: AsyncSession = Depends(get_db),
) -> InitData:
    telegram = getattr(request.app.state, "telegram", None)
    if not await is_staff(session, identity.tg_id, get_settings(), telegram):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="staff_only")
    return identity


def _staff_row(row: ShopProduct) -> dict[str, object]:
    payload = _catalog_row(row)
    payload.update(
        {
            "price_min": _money(row.price_min),
            "hidden": bool(row.staff_hidden),
            "manual": is_manual(row),
            "published": bool(row.published),
            "family_code": row.family,
            "colors": staff_colors(row),
            "images": [
                {"color": color, "file": file_id} for color, file_id in image_map(row).items()
            ],
        }
    )
    return payload


@router.get("/me")
async def staff_me(
    request: Request,
    identity: InitData = Depends(require_init_data),
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    telegram = getattr(request.app.state, "telegram", None)
    return {"staff": await is_staff(session, identity.tg_id, get_settings(), telegram)}


@router.get("/products")
async def staff_products(
    _: InitData = Depends(require_staff),
    session: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    rows = list(
        (
            await session.scalars(
                select(ShopProduct)
                .where(ShopProduct.active.is_(True))
                .order_by(ShopProduct.family.asc(), ShopProduct.title.asc())
            )
        ).all()
    )
    return {"items": [_staff_row(row) for row in rows]}


@router.post("/products")
async def staff_create(
    body: ManualIn,
    identity: InitData = Depends(require_staff),
    session: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    if not allow_staff_write(identity.tg_id):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="rate_limited")
    try:
        row = await create_manual(session, title=body.title, family=body.family, price_raw=body.price)
    except StaffError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.code) from exc
    return _staff_row(row)


@router.patch("/products/{product_id}")
async def staff_patch(
    product_id: int,
    body: PatchIn,
    identity: InitData = Depends(require_staff),
    session: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    if not allow_staff_write(identity.tg_id):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="rate_limited")
    row = await session.get(ShopProduct, product_id)
    if row is None or not row.active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not_found")
    try:
        row = await patch_product(
            session,
            row,
            title=body.title,
            family=body.family,
            price_raw=body.price,
            hidden=body.hidden,
        )
    except StaffError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.code) from exc
    return _staff_row(row)


@router.post("/products/{product_id}/photo")
async def staff_photo(
    product_id: int,
    request: Request,
    color: str = Query(default=""),
    identity: InitData = Depends(require_staff),
    session: AsyncSession = Depends(get_db),
    telegram: TelegramClient = Depends(get_telegram_client),
) -> dict[str, object]:
    del telegram
    if not allow_staff_write(identity.tg_id):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="rate_limited")
    row = await session.get(ShopProduct, product_id)
    if row is None or not row.active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not_found")
    payload = await request.body()
    try:
        file_key = save_local_photo(payload)
    except PhotoError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.code) from exc
    active = list(
        (await session.scalars(select(ShopProduct).where(ShopProduct.active.is_(True)))).all()
    )
    row = await set_product_photo(session, row, file_key=file_key, color=color, active_rows=active)
    return _staff_row(row)
