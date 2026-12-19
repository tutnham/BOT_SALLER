import asyncio
import hashlib
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import ShopProduct
from app.services.sync_service import sync_catalog
from tests.fakes import FakeTelegram
from tests.test_flow import _engine, _sign, client

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32

# pytest collects the imported fixture
assert client


def _family_codes(payload: dict) -> list[str]:
    families = payload["families"]
    if families and isinstance(families[0], dict):
        return [str(row["code"]) for row in families]
    return [str(row) for row in families]


def _iphone_item(test_client) -> dict:
    catalog = test_client.get("/api/catalog", params={"family": "iphone"}).json()
    return catalog["items"][0]


async def _seed_roles(url: str) -> None:
    engine = _engine(url)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE IF NOT EXISTS owners (telegram_id INTEGER PRIMARY KEY)"))
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS employees ("
                "telegram_id INTEGER PRIMARY KEY, active INTEGER NOT NULL DEFAULT 1)"
            )
        )
        await conn.execute(text("INSERT OR IGNORE INTO owners (telegram_id) VALUES (5)"))
        await conn.execute(
            text("INSERT OR IGNORE INTO employees (telegram_id, active) VALUES (8, 1), (9, 0)")
        )
    await engine.dispose()


def test_home_catalog_returns_family_tiles_not_generations(client) -> None:
    test_client, _fake = client
    home = test_client.get("/api/catalog").json()
    assert home["items"] == []
    codes = _family_codes(home)
    assert "iphone" in codes
    assert "Чехол" in codes
    iphone = next(row for row in home["families"] if isinstance(row, dict) and row["code"] == "iphone")
    assert iphone["label"] == "iPhone"
    assert str(iphone["image_url"]).startswith("/api/media/")
    generations = test_client.get("/api/catalog", params={"family": "iphone"}).json()
    assert generations["items"][0]["title"] == "iPhone 16 Pro"


def test_hidden_product_leaves_catalog_and_order(client, tmp_path: Path) -> None:
    test_client, _fake = client
    item = _iphone_item(test_client)

    async def hide() -> None:
        engine = _engine("sqlite+aiosqlite:///" + (tmp_path / "shop.db").as_posix())
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            product = await session.get(ShopProduct, item["id"])
            assert product is not None
            product.staff_hidden = True
            await session.commit()
        await engine.dispose()

    asyncio.run(hide())
    generations = test_client.get("/api/catalog", params={"family": "iphone"}).json()
    assert generations["items"] == []
    denied = test_client.post(
        "/api/orders",
        json={
            "idempotency_key": "hidden-order-1",
            "name": "Анна",
            "phone": "+79990000000",
            "comment": "",
            "items": [{"product_id": item["id"], "sku_key": "sku-black", "qty": 1}],
        },
        headers={"X-Telegram-Init-Data": _sign()},
    )
    assert denied.status_code == 400
    assert denied.json()["detail"] == "unavailable"


def test_hide_survives_price_sync(client, tmp_path: Path) -> None:
    test_client, _fake = client
    item = _iphone_item(test_client)
    url = "sqlite+aiosqlite:///" + (tmp_path / "shop.db").as_posix()

    async def run() -> None:
        engine = _engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            product = await session.get(ShopProduct, item["id"])
            assert product is not None
            product.staff_hidden = True
            await session.commit()
            await session.execute(
                text("UPDATE price_list_items SET price = 101000 WHERE sku_key = 'sku-black'")
            )
            await session.commit()
            fake = FakeTelegram()
            result = await sync_catalog(session, fake, owners_chat_id=-1002)
            assert result["applied"] == 1
            await session.refresh(product)
            assert product.staff_hidden is True
            assert product.active is True
        await engine.dispose()

    asyncio.run(run())
    generations = test_client.get("/api/catalog", params={"family": "iphone"}).json()
    assert generations["items"] == []


def test_staff_me_and_writes(client, tmp_path: Path) -> None:
    test_client, fake = client
    url = "sqlite+aiosqlite:///" + (tmp_path / "shop.db").as_posix()
    asyncio.run(_seed_roles(url))

    guest = test_client.get("/api/staff/me", headers={"X-Telegram-Init-Data": _sign(42)})
    assert guest.status_code == 200
    assert guest.json() == {"staff": False}

    broken = test_client.get("/api/staff/me", headers={"X-Telegram-Init-Data": "bad"})
    assert broken.status_code == 403

    owner = {"X-Telegram-Init-Data": _sign(5, "owner")}
    worker = {"X-Telegram-Init-Data": _sign(8, "worker")}
    inactive = {"X-Telegram-Init-Data": _sign(9, "off")}
    assert test_client.get("/api/staff/me", headers=owner).json() == {"staff": True}
    assert test_client.get("/api/staff/me", headers=worker).json() == {"staff": True}
    assert test_client.get("/api/staff/me", headers=inactive).json() == {"staff": False}

    listed = test_client.get("/api/staff/products", headers=owner)
    assert listed.status_code == 200
    price_card = next(row for row in listed.json()["items"] if row["title"] == "iPhone 16 Pro")
    locked = test_client.patch(
        f"/api/staff/products/{price_card['id']}",
        json={"price": "1.00", "title": "Чужое"},
        headers=owner,
    )
    assert locked.status_code == 400
    assert locked.json()["detail"] == "price_locked"

    hidden = test_client.patch(
        f"/api/staff/products/{price_card['id']}",
        json={"hidden": True},
        headers=worker,
    )
    assert hidden.status_code == 200
    assert hidden.json()["hidden"] is True
    assert test_client.get("/api/catalog", params={"family": "iphone"}).json()["items"] == []

    shown = test_client.patch(
        f"/api/staff/products/{price_card['id']}",
        json={"hidden": False},
        headers=owner,
    )
    assert shown.status_code == 200
    assert test_client.get("/api/catalog", params={"family": "iphone"}).json()["items"]

    denied = test_client.post(
        "/api/staff/products",
        json={"title": "Кабель", "family": "own", "price": "900.00"},
        headers={"X-Telegram-Init-Data": _sign(42)},
    )
    assert denied.status_code == 403

    created = test_client.post(
        "/api/staff/products",
        json={"title": "Кабель", "family": "own", "price": "900.50"},
        headers=worker,
    )
    assert created.status_code == 200
    body = created.json()
    assert body["price_min"] == "900.50"
    assert body["manual"] is True
    product_id = body["id"]

    photo = test_client.post(
        f"/api/staff/products/{product_id}/photo",
        content=JPEG,
        headers={**worker, "Content-Type": "image/jpeg"},
    )
    assert photo.status_code == 200
    home = test_client.get("/api/catalog").json()
    assert "Кабель" in _family_codes(home)

    calls = {"n": 0}
    original = fake.get_file_path

    async def counted(file_id: str) -> str:
        calls["n"] += 1
        return await original(file_id)

    fake.get_file_path = counted  # type: ignore[method-assign]
    media = test_client.get(f"/api/media/{product_id}.jpg")
    assert media.status_code == 200
    assert media.content.startswith(b"\xff\xd8\xff")
    assert calls["n"] == 0

    edited = test_client.patch(
        f"/api/staff/products/{product_id}",
        json={"title": "Кабель USB", "price": "950.00", "family": "iphone"},
        headers=owner,
    )
    assert edited.status_code == 200
    assert edited.json()["title"] == "Кабель USB"
    assert edited.json()["price_min"] == "950.00"
    digest = hashlib.sha256(JPEG).hexdigest()
    assert digest
