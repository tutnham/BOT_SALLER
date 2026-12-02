"""Поставщик для ручной цены: одно правило и для бота, и для мини-аппа."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Quote, RequestPriceSelection


async def resolve_manual_price_supplier(
    session: AsyncSession,
    *,
    request_id: int,
) -> int | None:
    """Единственная котировка → её поставщик; иначе — поставщик опубликованного выбора.

    ``None`` означает «вывести некому»: вызывающий показывает свой prompt.
    """
    supplier_ids = (
        await session.execute(
            select(Quote.supplier_id).where(Quote.request_id == request_id)
        )
    ).scalars().all()
    if len(supplier_ids) == 1:
        return int(supplier_ids[0])
    # Котировок нет или их несколько: берём поставщика из опубликованной цены прайса.
    return await session.scalar(
        select(RequestPriceSelection.selected_supplier_id)
        .where(
            RequestPriceSelection.request_id == request_id,
            RequestPriceSelection.status == "published",
        )
        .order_by(RequestPriceSelection.id.desc())
        .limit(1)
    )
