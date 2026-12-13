import hashlib
import hmac
import json
import time
from decimal import Decimal
from urllib.parse import urlencode

from app.api.auth import verify_init_data
from app.services.orders import OrderLineIn, price_lines
from app.services.photos import largest_file_id, needs_photo_request, parse_callback, photo_keyboard
from app.services.projection import ProductDraft, VariantDraft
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


def test_order_uses_draft_price_not_a_missing_sku() -> None:
    variant = VariantDraft("sku-black", "Black", "EU", "eSIM", "t", Decimal("1000.00"))
    draft = ProductDraft("key", "iphone", "16", "Pro", "256", "iPhone 16 Pro 256", Decimal("1000.00"), ("sku-black",), (variant,))
    products = {7: ("key", True, True)}
    priced = price_lines([OrderLineIn(7, "sku-black", 2)], products=products, drafts={"key": draft})
    assert priced.total == Decimal("2000.00")
    try:
        price_lines([OrderLineIn(7, "other", 1)], products=products, drafts={"key": draft})
    except Exception as exc:
        assert exc.code == "price_changed"
    else:
        raise AssertionError("expected price_changed")


def test_photo_keyboard_and_largest_file() -> None:
    text, markup = photo_keyboard([(1, "iPhone 16 Pro 256"), (2, "iPad Air")], 0)
    assert "Прочее" in text
    assert markup["inline_keyboard"][0][0]["text"] == "iPhone 16 Pro 256"
    assert markup["inline_keyboard"][0][0]["callback_data"] == "img:1:0"
    assert parse_callback("imgc:iphone") == ("cat", "iphone")
    assert parse_callback("img:15:2") == ("img", "15", "2")
    assert parse_callback("ord:ok:9") == ("ord", "ok", "9")
    assert parse_callback("nope") is None
    assert largest_file_id([{"file_id": "a", "file_size": 1}, {"file_id": "b", "file_size": 50}]) == "b"
    now = datetime.now(UTC)
    assert needs_photo_request(active=True, image_file_id=None, image_requested_at=now, now=now, cooldown=timedelta(hours=24)) is False
    assert needs_photo_request(active=True, image_file_id="x", image_requested_at=None, now=now, cooldown=timedelta(hours=24)) is False
