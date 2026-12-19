import asyncio
import json
import time
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import hashlib
import hmac
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.auth import InitData
from app.bot.handlers import handle_update
from app.config import get_settings
from app.db.base import Base
from app.db.models import ShopProduct, ShopSyncState
from app.db.session import dispose_engine, get_db, get_session_factory
from app.main import app, create_app
from app.services.order_flow import place_order, retry_undelivered_orders
from app.services.orders import OrderLineIn
from app.services.sync_service import sync_catalog
from tests.fakes import FakeTelegram

TOKEN = "123456:TESTTOKEN"


def _wait_for_sent(fake: FakeTelegram, predicate, attempts: int = 100) -> None:
    for _ in range(attempts):
        if predicate(fake.sent):
            return
        time.sleep(0.01)
    raise AssertionError("timeout waiting for telegram send")


def _init(connection) -> None:
    Base.metadata.create_all(connection)
    connection.execute(
        text(
            """
            CREATE TABLE price_list_drafts (
                id INTEGER PRIMARY KEY,
                status TEXT NOT NULL,
                approved_at TEXT,
                review_sources TEXT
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
        product = await session.scalar(select(ShopProduct).where(ShopProduct.title == "iPhone 16 Pro"))
        assert product is not None
        assert product.published is False
        product.image_file_id = "file-1"
        product.published = True
        session.add(
            ShopProduct(
                product_key="manual:test",
                family="other",
                title="Чехол",
                price_min=Decimal("1500.00"),
                sku_keys=["manual"],
                variants=[{"sku_key": "manual", "price": "1500.00", "label": "Базовая"}],
                image_file_id="file-manual",
                active=True,
                published=True,
            )
        )
        await session.commit()
    await engine.dispose()


def _sign(user_id: int = 42, username: str = "client") -> str:
    user = json.dumps(
        {"id": user_id, "username": username, "first_name": "Ann"}, separators=(",", ":")
    )
    fields = {"auth_date": str(int(time.time())), "query_id": "q", "user": user}
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = "sqlite+aiosqlite:///" + (tmp_path / "shop.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path / "media"))
    get_settings.cache_clear()
    asyncio.run(dispose_engine())
    asyncio.run(_prepare(url))
    factory = get_session_factory()
    fake = FakeTelegram()

    async def override():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override
    with TestClient(app) as test_client:
        app.state.telegram = fake
        yield test_client, fake
    app.dependency_overrides.clear()
    asyncio.run(dispose_engine())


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
    home = test_client.get("/api/catalog").json()
    family_codes = [row["code"] for row in home["families"]]
    assert "Чехол" in family_codes
    assert "other" not in family_codes
    catalog = test_client.get("/api/catalog", params={"family": "iphone"}).json()
    item = catalog["items"][0]
    assert item["title"] == "iPhone 16 Pro"
    assert item["price_min"] == "100000.00"
    manual = test_client.get("/api/catalog", params={"family": "Чехол"}).json()["items"][0]
    assert manual["family"] == "Чехол"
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
    _wait_for_sent(fake, lambda sent: any(row["chat_id"] == -1001 for row in sent))
    staff = [row for row in fake.sent if row["chat_id"] == -1001]
    assert len(staff) == 1
    assert "Анна" in staff[0]["text"]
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


def test_replace_photo_keeps_color_on_the_button(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "replace-photo.db").as_posix()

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
                    generation="15",
                    variant="",
                    storage="",
                    title="iPhone 15 256",
                    price_min=100,
                    sku_keys=["sku"],
                    variants=[{"color": "Black", "sku_key": "sku", "price": "100.00"}],
                    image_file_id="old",
                    active=True,
                    published=True,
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
                        "id": "edit",
                        "data": "imge",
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
                    "callback_query": {
                        "id": "cat",
                        "data": "imge:iphone",
                        "from": {"id": 5},
                        "message": {"chat": {"id": -1002}, "message_id": 3},
                    }
                },
                settings,
            )
            assert fake.edits[-1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "Black · iPhone 15"
            await handle_update(
                session,
                fake,
                {
                    "callback_query": {
                        "id": "pick",
                        "data": f"imgr:{product_id}:0",
                        "from": {"id": 5},
                        "message": {"chat": {"id": -1002}, "message_id": 3},
                    }
                },
                settings,
            )
            assert "Жду новое фото" in fake.sent[-1]["text"]
            assert "Black" in fake.sent[-1]["text"]
            await handle_update(
                session,
                fake,
                {
                    "message": {
                        "chat": {"id": -1002},
                        "from": {"id": 5},
                        "photo": [{"file_id": "new-color", "file_size": 40}],
                    }
                },
                settings,
            )
            product = await session.get(ShopProduct, product_id)
            assert product is not None
            assert product.image_file_id == "new-color"
            assert any("Фото обновлено" in item["text"] and "Black" in item["text"] for item in fake.sent)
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
            assert opened["reply_markup"]["inline_keyboard"][0][0]["text"] == "iPhone 16 Pro"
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


def test_staff_send_failure_alerts_then_retries_once(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "delivery.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            product = ShopProduct(
                product_key="abc",
                family="iphone",
                generation="16",
                variant="Pro",
                storage="256",
                title="iPhone 16 Pro 256",
                price_min=Decimal("100000.00"),
                sku_keys=["sku-black"],
                variants=[{"sku_key": "sku-black", "price": "100000.00", "label": "Black"}],
                image_file_id="file-1",
                active=True,
                published=True,
            )
            session.add(product)
            await session.commit()
            await session.refresh(product)
            fake = FakeTelegram(fail_chats={-1001})
            settings = get_settings()
            with patch("app.services.order_flow.get_session_factory", return_value=factory):
                order, created = await place_order(
                    session,
                    fake,
                    identity=InitData(tg_id=42, auth_date=1, username="client"),
                    idempotency_key="order-key-9",
                    name="Анна",
                    phone="+79990000000",
                    comment="",
                    lines=[OrderLineIn(int(product.id), "sku-black", 1)],
                    staff_chat_id=settings.shop_staff_chat_id,
                    owners_chat_id=settings.shop_owners_chat_id,
                )
                for _ in range(100):
                    await session.refresh(order)
                    if order.customer_message_id is not None:
                        break
                    await asyncio.sleep(0.01)
                await session.refresh(order)
            assert created is True
            assert order.staff_message_id is None
            customer = [item for item in fake.sent if item["chat_id"] == 42]
            assert len(customer) == 1
            assert "iPhone 16 Pro 256" in customer[0]["text"]
            assert "Поставщик" not in customer[0]["text"]
            assert customer[0]["reply_markup"] is None
            alerts = [item for item in fake.sent if item["chat_id"] == -1002]
            assert len(alerts) == 1
            assert "не ушёл" in alerts[0]["text"]
            assert alerts[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ord:retry:{order.id}"
            fake.fail_chats.clear()
            await retry_undelivered_orders(
                session,
                fake,
                staff_chat_id=settings.shop_staff_chat_id,
                owners_chat_id=settings.shop_owners_chat_id,
            )
            staff = [item for item in fake.sent if item["chat_id"] == -1001]
            assert len(staff) == 1
            await session.refresh(order)
            assert order.staff_message_id is not None
            await retry_undelivered_orders(
                session,
                fake,
                staff_chat_id=settings.shop_staff_chat_id,
                owners_chat_id=settings.shop_owners_chat_id,
            )
            staff = [item for item in fake.sent if item["chat_id"] == -1001]
            assert len(staff) == 1
            customer = [item for item in fake.sent if item["chat_id"] == 42]
            assert len(customer) == 1
            await session.refresh(order)
            assert order.customer_message_id is not None
        await engine.dispose()

    asyncio.run(run())


def test_same_draft_price_edit_updates_showcase(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "hash.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(_init)
        async with factory() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO price_list_drafts (id, status, approved_at, review_sources)
                    VALUES (1, 'approved', '2026-12-12T07:00:00+00:00', :sources)
                    """
                ),
                {"sources": '[{"sku_key":"sku-black","supplier_id":12,"channel":"BigOpt"}]'},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO price_list_items
                        (id, draft_id, brand, family, generation, variant, storage, color, region, sim, title, price, sku_key)
                    VALUES
                        (1, 1, 'Apple', 'iphone', '16', 'Pro', '256', 'Black', 'EU', 'eSIM', 'raw', 100000, 'sku-black')
                    """
                )
            )
            await session.commit()
            fake = FakeTelegram()
            first = await sync_catalog(session, fake, owners_chat_id=-1002)
            assert first["applied"] == 1
            await session.execute(text("UPDATE price_list_items SET price = 105000 WHERE id = 1"))
            await session.commit()
            second = await sync_catalog(session, fake, owners_chat_id=-1002)
            assert second["applied"] == 1
            product = await session.scalar(select(ShopProduct))
            assert product is not None
            assert product.price_min == Decimal("105000.00")
            assert product.variants[0]["supplier_id"] == "12"
            assert product.variants[0]["supplier_name"] == "BigOpt"

            await session.execute(
                text(
                    "UPDATE price_list_items SET color = 'White', title = 'White 256' "
                    "WHERE id = 1"
                )
            )
            await session.commit()
            third = await sync_catalog(session, fake, owners_chat_id=-1002)
            assert third["applied"] == 1
            await session.refresh(product)
            assert product.variants[0]["color"] == "White"
            assert product.variants[0]["title"] == "White 256"

            state = await session.get(ShopSyncState, 1)
            assert state is not None
            assert state.last_price_hash
        await engine.dispose()

    asyncio.run(run())


def test_order_total_matches_showcase_not_a_later_draft(client, tmp_path: Path) -> None:
    test_client, _fake = client

    async def bump() -> None:
        engine = _engine("sqlite+aiosqlite:///" + (tmp_path / "shop.db").as_posix())
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE price_list_items SET price = 105000 WHERE sku_key = 'sku-black'")
            )
        await engine.dispose()

    asyncio.run(bump())
    catalog = test_client.get("/api/catalog", params={"family": "iphone"}).json()
    item = catalog["items"][0]
    detail = test_client.get(f"/api/products/{item['id']}").json()
    variant = next(row for row in detail["variants"] if row["sku_key"] == "sku-black")
    assert variant["price"] == "100000.00"
    assert "supplier_id" not in variant
    assert "supplier_name" not in variant
    made = test_client.post(
        "/api/orders",
        json={
            "idempotency_key": "order-key-showcase",
            "name": "Анна",
            "phone": "+79990000000",
            "comment": "",
            "items": [{"product_id": item["id"], "sku_key": "sku-black", "qty": 1}],
        },
        headers={"X-Telegram-Init-Data": _sign()},
    )
    assert made.status_code == 200
    assert made.json()["total"] == variant["price"]


def test_foreign_idempotency_key_does_not_return_other_order(client) -> None:
    test_client, fake = client
    item = test_client.get("/api/catalog", params={"family": "iphone"}).json()["items"][0]
    body = {
        "idempotency_key": "shared-key-1",
        "name": "Анна",
        "phone": "+79990000001",
        "comment": "",
        "items": [{"product_id": item["id"], "sku_key": "sku-black", "qty": 1}],
    }
    first = test_client.post("/api/orders", json=body, headers={"X-Telegram-Init-Data": _sign(42, "client")})
    other = {**body, "name": "Борис", "phone": "+79990000002"}
    second = test_client.post(
        "/api/orders", json=other, headers={"X-Telegram-Init-Data": _sign(99, "other")}
    )
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["created"] is True
    assert second.json()["id"] != first.json()["id"]
    _wait_for_sent(fake, lambda sent: sum(1 for item in sent if item["chat_id"] == -1001) >= 2)
    cards = [item["text"] for item in fake.sent if item["chat_id"] == -1001]
    boris = next(card for card in cards if "Борис" in card)
    assert "+79990000001" not in boris


def test_duplicate_update_id_sends_once(client) -> None:
    test_client, fake = client
    payload = {"update_id": 50, "message": {"chat": {"id": 7}, "text": "/start"}}
    headers = {"X-Telegram-Bot-Api-Secret-Token": "hook-secret"}
    assert test_client.post("/telegram/webhook", json=payload, headers=headers).status_code == 200
    sent = len(fake.sent)
    assert sent >= 1
    assert test_client.post("/telegram/webhook", json=payload, headers=headers).status_code == 200
    assert len(fake.sent) == sent


def test_broken_owners_lookup_alerts(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "owners.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            fake = FakeTelegram()
            await handle_update(
                session,
                fake,
                {"message": {"chat": {"id": 5}, "from": {"id": 5}, "text": "/start"}},
                get_settings(),
            )
            assert any(
                item["chat_id"] == -1002 and "Чтение owners сломалось" in item["text"]
                for item in fake.sent
            )
        await engine.dispose()

    asyncio.run(run())


def test_background_delivery_exception_alerts_owners(tmp_path: Path) -> None:
    url = "sqlite+aiosqlite:///" + (tmp_path / "bg_fail.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            product = ShopProduct(
                product_key="bgfail",
                family="iphone",
                generation="16",
                variant="Pro",
                storage="256",
                title="iPhone 16 Pro 256",
                price_min=Decimal("100000.00"),
                sku_keys=["sku-black"],
                variants=[{"sku_key": "sku-black", "price": "100000.00", "label": "Black"}],
                image_file_id="file-1",
                active=True,
                published=True,
            )
            session.add(product)
            await session.commit()
            await session.refresh(product)
            fake = FakeTelegram()
            settings = get_settings()

            async def boom(*args, **kwargs):
                raise RuntimeError("delivery boom")

            with (
                patch("app.services.order_flow.get_session_factory", return_value=factory),
                patch("app.services.order_flow.deliver_staff_card", side_effect=boom),
            ):
                order, created = await place_order(
                    session,
                    fake,
                    identity=InitData(tg_id=77, auth_date=1, username="client"),
                    idempotency_key="bg-fail-key",
                    name="Анна",
                    phone="+79990000000",
                    comment="",
                    lines=[OrderLineIn(int(product.id), "sku-black", 1)],
                    staff_chat_id=settings.shop_staff_chat_id,
                    owners_chat_id=settings.shop_owners_chat_id,
                )
                for _ in range(100):
                    if any(item["chat_id"] == settings.shop_owners_chat_id for item in fake.sent):
                        break
                    await asyncio.sleep(0.01)
            assert created is True
            assert order.id is not None
            alerts = [
                item
                for item in fake.sent
                if item["chat_id"] == settings.shop_owners_chat_id
            ]
            assert len(alerts) == 1
            assert "внутренняя ошибка доставки" in alerts[0]["text"]
        await engine.dispose()

    asyncio.run(run())


def test_order_rate_limit(client) -> None:
    test_client, _fake = client
    item = test_client.get("/api/catalog", params={"family": "iphone"}).json()["items"][0]
    headers = {"X-Telegram-Init-Data": _sign(77, "limit")}
    last = None
    for index in range(11):
        last = test_client.post(
            "/api/orders",
            json={
                "idempotency_key": f"rate-key-{index:02d}",
                "name": "Анна",
                "phone": "+79990000000",
                "comment": "",
                "items": [{"product_id": item["id"], "sku_key": "sku-black", "qty": 1}],
            },
            headers=headers,
        )
    assert last is not None
    assert last.status_code == 429


def test_spa_keeps_api_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = tmp_path / "index.html"
    index.write_text("<!doctype html><title>shop</title>", encoding="utf-8")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app-abc123.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setenv("WEB_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        application = create_app()
        with TestClient(application) as test_client:
            missing = test_client.get("/api/nope")
            assert missing.status_code == 404
            assert missing.headers["content-type"].startswith("application/json")
            page = test_client.get("/some/route")
            assert page.status_code == 200
            assert "shop" in page.text
            assert page.headers["cache-control"] == "no-cache"
            hashed = test_client.get("/assets/app-abc123.js")
            assert hashed.status_code == 200
            assert hashed.headers["cache-control"] == "public, max-age=31536000, immutable"
            assert test_client.get("/health").json()["status"] == "ok"
    finally:
        get_settings.cache_clear()
