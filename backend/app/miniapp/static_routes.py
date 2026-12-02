"""Статика мини-аппа раздаётся этим же процессом: один origin, без CORS и без mount.

Список файлов — allowlist: наружу не отдаётся ничего кроме трёх ассетов, поэтому
случайный путь внутри backend/ через URL недоступен.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

WEB_DIR = Path(__file__).resolve().parent / "web"

_ASSETS = {
    "": "index.html",
    "/": "index.html",
    "/index.html": "index.html",
    "/styles.css": "styles.css",
    "/app.js": "app.js",
}

_MEDIA_TYPES = {".css": "text/css", ".js": "application/javascript"}

router = APIRouter()


@router.get("/{asset:path}", include_in_schema=False)
async def serve(asset: str) -> FileResponse:
    name = _ASSETS.get(f"/{asset}" if asset else "")
    if name is None:
        # Неизвестный путь — тот же экран, что и для «откройте из меню бота».
        name = "index.html"
    path = WEB_DIR / name
    return FileResponse(path, media_type=_MEDIA_TYPES.get(path.suffix, "text/html"))
