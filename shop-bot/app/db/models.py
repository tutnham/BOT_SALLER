"""Таблицы витрины. Деньги — Numeric, не float."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def _json_doc():
    return JSONB().with_variant(JSON(), "sqlite")


def _pk():
    # SQLite autoincrement работает только у INTEGER PRIMARY KEY.
    return BigInteger().with_variant(Integer, "sqlite")


class ShopProduct(Base):
    __tablename__ = "shop_products"
    __table_args__ = (Index("ix_shop_products_family", "family"),)

    id: Mapped[int] = mapped_column(_pk(), primary_key=True, autoincrement=True)
    product_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    family: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    generation: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    variant: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    storage: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    price_min: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    sku_keys: Mapped[list[Any]] = mapped_column(_json_doc(), nullable=False)
    variants: Mapped[list[Any]] = mapped_column(_json_doc(), nullable=False)
    image_file_id: Mapped[str | None] = mapped_column(Text)
    color_images: Mapped[dict[str, Any]] = mapped_column(_json_doc(), nullable=False, default=dict)
    awaiting_photo_color: Mapped[str | None] = mapped_column(Text)
    published: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    staff_hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    row_hash: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    image_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    awaiting_photo_user_id: Mapped[int | None] = mapped_column(BigInteger)
    awaiting_photo_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ShopManualDraft(Base):
    """Черновик ручного товара: название, цена, затем фото."""

    __tablename__ = "shop_manual_drafts"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    step: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    family: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ShopOrder(Base):
    __tablename__ = "shop_orders"
    __table_args__ = (
        UniqueConstraint("tg_id", "idempotency_key", name="uq_shop_orders_tg_idempotency"),
    )

    id: Mapped[int] = mapped_column(_pk(), primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str] = mapped_column(Text, nullable=False)
    comment: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    items: Mapped[list[Any]] = mapped_column(_json_doc(), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="new")
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    staff_message_id: Mapped[int | None] = mapped_column(BigInteger)
    customer_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ShopSyncState(Base):
    __tablename__ = "shop_sync_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_draft_id: Mapped[int | None] = mapped_column(BigInteger)
    last_price_hash: Mapped[str | None] = mapped_column(Text)
    photo_message_id: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ShopUpdate(Base):
    __tablename__ = "shop_updates"

    update_id: Mapped[int] = mapped_column(_pk(), primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
