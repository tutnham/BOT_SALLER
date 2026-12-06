"""Статика мини-аппа раздаётся тем же процессом и не должна ничего отдавать лишнего.

Фикстура специально без БД: маршруты статики не трогают сессию, иначе проверка
бюджета и allowlist зависела бы от поднятого PostgreSQL.
"""

from __future__ import annotations

import gzip
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app

WEB_DIR = Path(__file__).resolve().parents[1] / "app" / "miniapp" / "web"
ASSETS = ("index.html", "app.js", "styles.css")
# Стеклянный слой styles.css (~6 KiB) поднял сырой бюджет с 96 KiB.
BUDGET_BYTES = 112 * 1024
WIRE_BUDGET_BYTES = 46 * 1024


@pytest_asyncio.fixture
async def static_client() -> AsyncGenerator[AsyncClient, None]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_index_served_without_session(static_client: AsyncClient) -> None:
    resp = await static_client.get("/miniapp/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "telegram-web-app.js" in resp.text


async def test_assets_have_their_content_types(static_client: AsyncClient) -> None:
    scripts = await static_client.get("/miniapp/app.js")
    styles = await static_client.get("/miniapp/styles.css")
    assert scripts.status_code == 200
    assert "application/javascript" in scripts.headers["content-type"]
    assert styles.status_code == 200
    assert "text/css" in styles.headers["content-type"]


async def test_unknown_path_falls_back_to_index(static_client: AsyncClient) -> None:
    index = (await static_client.get("/miniapp/")).text
    for path in ("/miniapp/whatever", "/miniapp/deep/path.js"):
        resp = await static_client.get(path)
        assert resp.status_code == 200
        assert resp.text == index


async def test_paths_outside_the_allowlist_are_not_served(static_client: AsyncClient) -> None:
    index = (await static_client.get("/miniapp/")).text
    for path in (
        "/miniapp/config.py",
        "/miniapp/routes/session.py",
        "/miniapp/%2e%2e%2f%2e%2e%2fconfig.py",
        "/miniapp/web/app.js",
    ):
        resp = await static_client.get(path)
        assert resp.status_code == 200
        assert resp.text == index
        assert "miniapp_cookie_secure" not in resp.text
        assert "verify_init_data" not in resp.text


def test_first_load_stays_under_budget() -> None:
    raw = sum((WEB_DIR / name).stat().st_size for name in ASSETS)
    # Сырой размер — потолок редактируемости одного файла экрана; в сеть уходит gzip.
    assert raw < BUDGET_BYTES, f"{raw} bytes of {ASSETS}"
    wire = sum(len(gzip.compress((WEB_DIR / name).read_bytes())) for name in ASSETS)
    assert wire < WIRE_BUDGET_BYTES, f"{wire} gzipped bytes of {ASSETS}"


async def test_assets_are_served_compressed(static_client: AsyncClient) -> None:
    resp = await static_client.get("/miniapp/app.js", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert resp.headers.get("content-encoding") == "gzip"
    assert "async function screenHome" in resp.text
