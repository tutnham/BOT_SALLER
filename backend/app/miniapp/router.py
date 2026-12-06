"""Сборка маршрутов мини-аппа. main.py добавляет ровно этот роутер.

Порядок include важен: последним подключается раздача статики с catch-all, поэтому
он не перекрывает API-пути.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.miniapp.routes import (
    admin,
    conversations,
    dlq,
    inbox,
    price,
    reports,
    session,
    stats,
)
from app.miniapp.routes import requests as requests_routes
from app.miniapp.static_routes import router as static_router

router = APIRouter(prefix="/miniapp")
router.include_router(session.router)
router.include_router(requests_routes.router)
router.include_router(conversations.router)
router.include_router(inbox.router)
router.include_router(admin.router)
router.include_router(price.router)
router.include_router(reports.router)
router.include_router(dlq.router)
router.include_router(stats.router)
router.include_router(static_router)
