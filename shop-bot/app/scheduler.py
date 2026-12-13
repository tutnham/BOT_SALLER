"""Интервальная синхронизация витрины с утверждённым прайсом."""

from __future__ import annotations

from datetime import timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger

from app.config import get_settings
from app.db.session import get_session_factory
from app.services.order_flow import retry_undelivered_orders
from app.services.sync_service import sync_catalog


async def run_sync_once() -> None:
    settings = get_settings()
    factory = get_session_factory()
    from app.main import app

    async with factory() as session:
        await sync_catalog(
            session,
            app.state.telegram,
            owners_chat_id=settings.shop_owners_chat_id,
            cooldown=timedelta(hours=settings.photo_request_cooldown_hours),
        )
        await retry_undelivered_orders(
            session,
            app.state.telegram,
            staff_chat_id=settings.shop_staff_chat_id,
            owners_chat_id=settings.shop_owners_chat_id,
        )


def start_scheduler() -> AsyncIOScheduler | None:
    settings = get_settings()
    if not settings.scheduler_enabled or settings.sync_interval_minutes <= 0:
        return None
    scheduler = AsyncIOScheduler(timezone=settings.tz)
    scheduler.add_job(
        run_sync_once,
        "interval",
        minutes=settings.sync_interval_minutes,
        id="shop_sync",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    logger.info("shop sync every {} min", settings.sync_interval_minutes)
    return scheduler
