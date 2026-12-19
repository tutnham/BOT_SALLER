"""Витрина: webhook бота, API мини-аппа и статика одного origin."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from loguru import logger
from sqlalchemy import text

from app.api.routes import router as api_router
from app.api.staff_routes import router as staff_router
from app.bot.router import router as bot_router
from app.config import get_settings
from app.db.session import dispose_engine, get_session_factory
from app.scheduler import run_sync_once, start_scheduler
from app.telegram.client import TelegramClient, TelegramSendError


def _configure_logging() -> None:
    settings = get_settings()
    logger.remove()
    logger.add(sys.stderr, level=settings.log_level.upper(), diagnose=False, backtrace=False)
    token = settings.shop_bot_token

    def _patch(record: dict) -> None:
        if token and token in record["message"]:
            record["message"] = record["message"].replace(token, "***")

    logger.configure(patcher=_patch)  # type: ignore[arg-type]


def _web_dir() -> Path | None:
    settings = get_settings()
    if settings.web_dir:
        path = Path(settings.web_dir)
        return path if (path / "index.html").is_file() else None
    candidate = Path(__file__).resolve().parents[1] / "web"
    if (candidate / "index.html").is_file():
        return candidate
    return None


_RESERVED = ("api", "telegram", "health", "ready")


def _reserved_path(full_path: str) -> bool:
    path = full_path.strip("/")
    return any(path == prefix or path.startswith(prefix + "/") for prefix in _RESERVED)


def _static_response(path: Path, *, index: bool) -> FileResponse:
    if index:
        cache = "no-cache"
    elif "assets" in path.parts:
        cache = "public, max-age=31536000, immutable"
    else:
        cache = "no-cache"
    return FileResponse(path, headers={"Cache-Control": cache})


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    _configure_logging()
    settings = get_settings()
    app.state.http = httpx.AsyncClient(timeout=30)
    app.state.telegram = TelegramClient(settings.shop_bot_token, http=app.state.http)
    if settings.miniapp_url:
        try:
            await app.state.telegram.set_chat_menu_button(text="Витрина", url=settings.miniapp_url)
        except TelegramSendError:
            logger.warning("menu button was not set")
    if settings.sync_on_startup:
        try:
            await run_sync_once()
        except Exception:
            logger.exception("startup sync failed")
    scheduler = start_scheduler()
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        await app.state.http.aclose()
        await dispose_engine()


def create_app() -> FastAPI:
    application = FastAPI(title="shop-bot", lifespan=lifespan)
    application.include_router(api_router)
    application.include_router(staff_router)
    application.include_router(bot_router)

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/ready")
    async def ready() -> dict[str, str]:
        try:
            factory = get_session_factory()
            async with factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception as exc:
            logger.error("ready check failed: {}", exc)
            raise HTTPException(status_code=503, detail="db_unavailable") from exc
        return {"status": "ok"}

    web = _web_dir()
    if web is not None:
        spa_root = web.resolve()
        spa_index = spa_root / "index.html"
        application.state.spa_root = spa_root
        application.state.spa_index = spa_index if spa_index.is_file() else None

        @application.get("/{full_path:path}", include_in_schema=False)
        async def spa(full_path: str, request: Request) -> FileResponse:
            if _reserved_path(full_path):
                raise HTTPException(status_code=404, detail="not_found")
            root: Path = request.app.state.spa_root
            candidate = (root / full_path).resolve() if full_path else root / "index.html"
            if full_path and candidate.is_file() and candidate.is_relative_to(root):
                return _static_response(candidate, index=candidate.name == "index.html")
            index: Path | None = request.app.state.spa_index
            if index is None or not index.is_file():
                raise HTTPException(status_code=404, detail="miniapp_missing")
            return _static_response(index, index=True)

    return application


app = create_app()
