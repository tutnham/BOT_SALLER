"""Что видно на витрине: активно, опубликовано и не скрыто сотрудником."""

from __future__ import annotations

from app.db.models import ShopProduct


def on_showcase(row: ShopProduct) -> bool:
    return bool(row.active and row.published and not row.staff_hidden)


def refresh_published(row: ShopProduct) -> None:
    images = row.color_images if isinstance(row.color_images, dict) else {}
    has_photo = bool(images) or bool(row.image_file_id)
    row.published = bool(row.active and has_photo and not row.staff_hidden)
