import asyncio
import json
import time
from pathlib import Path

import hashlib
import hmac
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bot.handlers import handle_update
from app.config import get_settings
from app.db.base import Base
from app.db.models import ShopProduct
from app.db.session import get_db
from app.main import app
from app.services.sync_service import sync_catalog
from tests.fakes import FakeTelegram

TOKEN = "123456:TESTTOKEN"


def _init(connection) -> None:
    Base.metadata.create_all(connection)
    connection.execute(
        text(
            """
            CREATE TABLE price_list_drafts (
                id INTEGER PRIMARY KEY,
                status TEXT NOT NULL,
                approved_at TEXT
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE price_list_items (
                id INTEGER PRIMARY KEY,
                draft_id INTEGER,
                brand TEXT,
                family TEXT,
                generation TEXT,
                variant TEXT,
                storage TEXT,
                color TEXT,
                region TEXT,
                sim TEXT,
                title TEXT,
                price NUMERIC,
                sku_key TEXT
            )
            """
        )
    )


def _engine(url: str):
    return create_async_engine(url, connect_args={"check_same_thread": False})


async def _prepare(url: str) -> None:
    engine = _engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(_init)
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO price_list_drafts (id, status, approved_at) VALUES (1, 'approved', '2026-12-12T07:00:00+00:00')"
            )
        )
        await session.execute(
            text(
                """
                INSERT INTO price_list_items
                    (draft_id, brand, family, generation, variant, storage, color, region, sim, title, price, sku_key)
                VALUES
                    (1, 'Apple', 'iphone', '16', 'Pro', '256', 'Black', 'EU', 'eSIM', 'raw', 100000, 'sku-black'),
                    (1, 'Apple', 'iphone', '16', 'Pro', '256', 'White', 'EU', 'eSIM', 'raw', 110000, 'sku-white')
                """
            )
        )
        await session.commit()
        fake = FakeTelegram()
        first = await sync_catalog(session, fake, owners_chat_id=-1002)
        assert first["applied"] == 1
        assert len(fake.sent) == 1
        second = await sync_catalog(session, fake, owners_chat_id=-1002)
        assert second["applied"] == 0
        assert len(fake.sent) == 1
        product = await session.scalar(select(ShopProduct))
        assert product is not None
        assert product.published is False
        product.image_file_id = "file-1"
        product.published = True
        await session.commit()
    await engine.dispose()


def _sign() -> str:
    user = json.dumps({"id": 42, "username": "client", "first_name": "Ann"}, separators=(",", ":"))
    fields = {"auth_date": str(int(time.time())), "query_id": "q", "user": user}
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = "sqlite+aiosqlite:///" + (tmp_path / "shop.db").as_posix()
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path / "media"))
    get_settings.cache_clear()
    asyncio.run(_prepare(url))
    engine = _engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    fake = FakeTelegram()

    async def override():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override
    with TestClient(app) as test_client:
        app.state.telegram = fake
        yield test_client, fake
    app.dependency_overrides.clear()
    asyncio.run(engine.dispose())


def test_webhook_secret_and_start(client) -> None:
    test_client, fake = client
    denied = test_client.post("/telegram/webhook", json={"message": {"text": "/start"}})
    assert denied.status_code == 401
    opened = test_client.post(
        "/telegram/webhook",
        json={"message": {"chat": {"id": 7}, "text": "/start"}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
    )
    assert opened.status_code == 200
    assert fake.sent[-1]["text"].startswith("Витрина")
    assert test_client.get("/health").json()["status"] == "ok"


def test_catalog_and_idempotent_order(client) -> None:
    test_client, fake = client
    catalog = test_client.get("/api/catalog").json()
    item = catalog["items"][0]
    assert item["title"] == "iPhone 16 Pro 256"
    assert item["price_min"] == "100000.00"
    body = {
        "idempotency_key": "order-key-1",
        "name": "Анна",
        "phone": "+7 999 000 00 00",
        "comment": "самовывоз",
        "items": [{"product_id": item["id"], "sku_key": "sku-black", "qty": 2}],
    }
    headers = {"X-Telegram-Init-Data": _sign()}
    first = test_client.post("/api/orders", json=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["created"] is True
    assert first.json()["total"] == "200000.00"
    assert fake.sent[-1]["chat_id"] == -1001
    assert "Анна" in fake.sent[-1]["text"]
    second = test_client.post("/api/orders", json=body, headers=headers)
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["created"] is False
    assert test_client.post("/api/orders", json=body).status_code == 403
    media = test_client.get(item["image_url"])
    assert media.status_code == 200
    assert media.content.startswith(b"\xff\xd8\xff")


def test_photo_callback_publishes(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "photo.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            session.add(
                ShopProduct(
                    product_key="abc",
                    family="iphone",
                    generation="16",
                    variant="Pro",
                    storage="256",
                    title="iPhone 16 Pro 256",
                    price_min=100,
                    sku_keys=["sku"],
                    variants=[],
                    active=True,
                    published=False,
                )
            )
            await session.commit()
            product_id = int((await session.scalar(select(ShopProduct))).id)
            fake = FakeTelegram()
            settings = get_settings()
            await handle_update(
                session,
                fake,
                {
                    "callback_query": {
                        "id": "cb",
                        "data": f"img:{product_id}:0",
                        "from": {"id": 5},
                        "message": {"chat": {"id": -1002}, "message_id": 3},
                    }
                },
                settings,
            )
            await handle_update(
                session,
                fake,
                {
                    "message": {
                        "chat": {"id": -1002},
                        "from": {"id": 5},
                        "photo": [
                            {"file_id": "small", "file_size": 10},
                            {"file_id": "big", "file_size": 90},
                        ],
                    }
                },
                settings,
            )
            product = await session.get(ShopProduct, product_id)
            assert product is not None
            assert product.image_file_id == "big"
            assert product.published is True
            assert any("Опубликовано" in item["text"] for item in fake.sent)
        await engine.dispose()

    asyncio.run(run())


def test_owner_from_buyers_bot_publishes_in_private_chat(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "owner-photo.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("CREATE TABLE owners (telegram_id INTEGER PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO owners (telegram_id) VALUES (5)"))
        async with factory() as session:
            session.add(
                ShopProduct(
                    product_key="abc",
                    family="iphone",
                    generation="16",
                    variant="Pro",
                    storage="256",
                    title="iPhone 16 Pro 256",
                    price_min=100,
                    sku_keys=["sku"],
                    variants=[],
                    active=True,
                    published=False,
                )
            )
            await session.commit()
            product_id = int((await session.scalar(select(ShopProduct))).id)
            fake = FakeTelegram()
            settings = get_settings()
            await handle_update(
                session,
                fake,
                {"message": {"chat": {"id": 5}, "from": {"id": 5}, "text": "/start"}},
                settings,
            )
            menu = fake.sent[-1]
            assert menu["text"].startswith("Нет фото")
            assert menu["reply_markup"]["inline_keyboard"][0][0]["text"] == "iPhone"
            await handle_update(
                session,
                fake,
                {
                    "callback_query": {
                        "id": "cat",
                        "data": "imgc:iphone",
                        "from": {"id": 5},
                        "message": {"chat": {"id": 5}, "message_id": 2},
                    }
                },
                settings,
            )
            opened = fake.edits[-1]
            assert opened["reply_markup"]["inline_keyboard"][0][0]["text"] == "iPhone 16 Pro 256"
            await handle_update(
                session,
                fake,
                {
                    "callback_query": {
                        "id": "cb",
                        "data": f"img:{product_id}:0",
                        "from": {"id": 5},
                        "message": {"chat": {"id": 5}, "message_id": 2},
                    }
                },
                settings,
            )
            await handle_update(
                session,
                fake,
                {
                    "message": {
                        "chat": {"id": 5},
                        "from": {"id": 5},
                        "photo": [{"file_id": "owner-photo", "file_size": 20}],
                    }
                },
                settings,
            )
            product = await session.get(ShopProduct, product_id)
            assert product is not None
            assert product.image_file_id == "owner-photo"
            assert product.published is True
            refreshed = fake.edits[-1]
            labels = [
                button["text"]
                for row in refreshed["reply_markup"]["inline_keyboard"]
                for button in row
            ]
            assert "iPhone 16 Pro 256" not in labels
            assert "iPhone" not in labels
            stranger = FakeTelegram()
            await handle_update(
                session,
                stranger,
                {
                    "message": {
                        "chat": {"id": 9},
                        "from": {"id": 9},
                        "photo": [{"file_id": "nope", "file_size": 20}],
                    }
                },
                settings,
            )
            assert stranger.sent == []
            assert product.image_file_id == "owner-photo"
        await engine.dispose()

    asyncio.run(run())
