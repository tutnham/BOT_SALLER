import hashlib
import hmac
import json
import time
from decimal import Decimal
from urllib.parse import urlencode

import pytest

from types import SimpleNamespace

from app.api.auth import verify_init_data
from app.api.routes import catalog_family
from app.services.orders import OrderError, OrderLineIn, order_card, price_lines
from app.services.photos import (
    button_label,
    manual_category_keyboard,
    largest_file_id,
    needs_photo_request,
    parse_callback,
    fill_shared_photo_gaps,
    listed_photo_slots,
    photo_button_label,
    photo_keyboard,
    photo_slots,
)
from datetime import UTC, datetime, timedelta


TOKEN = "123456:TESTTOKEN"


def sign(fields: dict[str, str], token: str = TOKEN) -> str:
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    signed = dict(fields)
    signed["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(signed)


def valid_init() -> str:
    user = json.dumps({"id": 42, "username": "client", "first_name": "Ann"}, separators=(",", ":"))
    return sign({"auth_date": str(int(time.time())), "query_id": "q", "user": user})


def test_init_data_accepts_valid_signature() -> None:
    identity = verify_init_data(valid_init(), bot_token=TOKEN)
    assert identity is not None
    assert identity.tg_id == 42
    assert identity.username == "client"


def test_init_data_rejects_bad_signature_and_stale() -> None:
    raw = valid_init().replace("hash=", "hash=ab", 1)
    assert verify_init_data(raw, bot_token=TOKEN) is None
    user = json.dumps({"id": 42}, separators=(",", ":"))
    stale = sign({"auth_date": str(int(time.time()) - 9 * 24 * 3600), "user": user})
    assert verify_init_data(stale, bot_token=TOKEN) is None


def test_order_uses_showcase_variant_price() -> None:
    products = {
        7: (
            True,
            True,
            "iPhone 16 Pro 256",
            [{"sku_key": "sku-black", "price": "1000.00", "label": "Black"}],
        )
    }
    priced = price_lines([OrderLineIn(7, "sku-black", 2)], products=products)
    assert priced.total == Decimal("2000.00")
    with pytest.raises(OrderError) as caught:
        price_lines([OrderLineIn(7, "other", 1)], products=products)
    assert caught.value.code == "price_changed"


def test_order_card_shows_supplier() -> None:
    card = order_card(
        order_id=1,
        status="new",
        name="Анна",
        phone="+79990000000",
        username=None,
        tg_id=42,
        comment="",
        items=[
            {
                "title": "iPhone 15 Black",
                "label": "256",
                "qty": 1,
                "price": "70000.00",
                "supplier_id": "12",
                "supplier_name": "BigOpt",
            }
        ],
        total=Decimal("70000.00"),
    )
    assert "Поставщик: BigOpt #12" in card


def test_manual_category_keeps_known_family() -> None:
    markup = manual_category_keyboard(["iphone", "other", "samsung"])
    labels = [row[0]["text"] for row in markup["inline_keyboard"]]
    assert labels == ["iPhone", "Samsung", "Отдельная кнопка"]
    own = SimpleNamespace(product_key="manual:a", family="other", title="Чехол")
    placed = SimpleNamespace(product_key="manual:b", family="iphone", title="Чехол")
    assert catalog_family(own) == "Чехол"
    assert catalog_family(placed) == "iphone"


def test_photo_keyboard_and_largest_file() -> None:
    text, markup = photo_keyboard([(1, "iPhone 16 Pro 256"), (2, "iPad Air")], 0)
    assert "Прочее" in text
    assert markup["inline_keyboard"][0][0]["text"] == "iPhone 16 Pro 256"
    assert markup["inline_keyboard"][0][0]["callback_data"] == "img:1:0:0"
    assert parse_callback("imgc:iphone") == ("cat", "iphone")
    assert parse_callback("addp") == ("add",)
    assert parse_callback("addf:iphone") == ("addfam", "iphone")
    assert parse_callback("addf:own") == ("addfam", "own")
    assert parse_callback("addf:nope") is None
    assert parse_callback("imge") == ("edit",)
    assert parse_callback("imge:iphone") == ("editcat", "iphone")
    assert parse_callback("imgr:15:0") == ("replace", "15", "0", "0")
    assert button_label("iPhone 16 Pro 256", [{"color": "Black"}]) == "Black · iPhone 16 Pro 256"
    assert button_label("iPhone 15 Black", [{"color": "Black"}]) == "iPhone 15 Black"
    variants = [
        {"color": "Black", "storage": "256"},
        {"color": "Black", "storage": "512"},
        {"color": "White", "storage": "256"},
    ]
    assert photo_button_label("iPhone 15 256", variants, "Black") == "Black · iPhone 15"
    assert photo_button_label("iPhone 15 512", variants, "Black 512GB") == "Black · iPhone 15"
    slots = photo_slots(type("Row", (), {"title": "iPhone 15 256", "variants": variants, "color_images": {}, "image_file_id": None})(), filled=False)
    assert [label for _, label in slots] == ["Black · iPhone 15", "White · iPhone 15"]
    split = [
        type("Row", (), {
            "id": 1,
            "title": "iPhone 15 256",
            "variants": [{"color": "Black", "storage": "256"}, {"color": "Black 512", "storage": "512"}],
            "color_images": {},
            "image_file_id": None,
            "active": True,
        })(),
        type("Row", (), {
            "id": 2,
            "title": "iPhone 15 512",
            "variants": [{"color": "Black", "storage": "512"}],
            "color_images": {},
            "image_file_id": None,
            "active": True,
        })(),
    ]
    listed = listed_photo_slots(split, filled=False)
    assert [(item[0], item[1]) for item in listed] == [(1, "Black · iPhone 15")]
    split[0].color_images = {"Black": "file-1"}
    assert fill_shared_photo_gaps(split) is True
    assert split[0].color_images["Black 512"] == "file-1"
    assert split[1].color_images["Black"] == "file-1"
    assert parse_callback("img:15:2") == ("img", "15", "0", "2")
    assert parse_callback("img:15:1:0") == ("img", "15", "1", "0")
    assert parse_callback("ord:ok:9") == ("ord", "ok", "9")
    assert parse_callback("ord:retry:9") == ("ord", "retry", "9")
    assert parse_callback("nope") is None
    assert largest_file_id([{"file_id": "a", "file_size": 1}, {"file_id": "b", "file_size": 50}]) == "b"
    now = datetime.now(UTC)
    assert needs_photo_request(active=True, image_file_id=None, image_requested_at=now, now=now, cooldown=timedelta(hours=24)) is False
    assert needs_photo_request(active=True, image_file_id="x", image_requested_at=None, now=now, cooldown=timedelta(hours=24)) is False
