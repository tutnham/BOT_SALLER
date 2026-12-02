"""Проверка ``Telegram.WebApp.initData`` и подпись session-cookie.

Порядок вывода ключей — строго по https://core.telegram.org/bots/webapps:
``secret_key = HMAC_SHA256(key="WebAppData", msg=bot_token)``. Обратный порядок
выглядит правдоподобно и падает на каждом реальном клиенте.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

from app.config import get_settings

COOKIE_NAME = "miniapp_session"
INIT_DATA_HEADER = "X-Telegram-Init-Data"

_SECRET_INFO = b"WebAppData"
_TOKEN_INFO = b"MiniAppSession"
_INIT_DATA_MAX_BYTES = 8192
_INIT_DATA_MAX_AGE_SECONDS = 24 * 3600
_INIT_DATA_MAX_FUTURE_SECONDS = 60
TOKEN_TTL_SECONDS = 12 * 3600


@dataclass(frozen=True)
class InitData:
    """Поля initData, которые мы проверили подписью бота."""

    tg_id: int
    auth_date: int
    username: str | None = None


def _secret_key(bot_token: str) -> bytes:
    return hmac.new(_SECRET_INFO, bot_token.encode("utf-8"), hashlib.sha256).digest()


def _token_key(bot_token: str) -> bytes:
    return hmac.new(_TOKEN_INFO, bot_token.encode("utf-8"), hashlib.sha256).digest()


def _hash_of(secret: bytes, check_string: str) -> str:
    return hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_init_data(raw: str | None) -> InitData | None:
    """None => не пускать. Никаких исключений и никаких секретов в логах."""
    if not raw or len(raw) > _INIT_DATA_MAX_BYTES:
        return None
    try:
        fields = dict(parse_qsl(raw, keep_blank_values=True))
    except ValueError:
        return None
    provided_hash = fields.get("hash")
    raw_auth_date = fields.get("auth_date")
    if not provided_hash or not raw_auth_date or not raw_auth_date.isdigit():
        return None
    auth_date = int(raw_auth_date)
    now = int(time.time())
    if now - auth_date > _INIT_DATA_MAX_AGE_SECONDS:
        return None
    if auth_date - now > _INIT_DATA_MAX_FUTURE_SECONDS:
        return None
    check_string = "\n".join(
        f"{key}={fields[key]}" for key in sorted(fields) if key != "hash"
    )
    expected = _hash_of(_secret_key(get_settings().telegram_bot_token), check_string)
    if not hmac.compare_digest(expected, provided_hash):
        return None
    user = _parse_json_object(fields.get("user"))
    raw_id = user.get("id") if user else fields.get("id")
    if raw_id is None or not str(raw_id).isdigit():
        return None
    username = user.get("username") if user else None
    return InitData(
        tg_id=int(str(raw_id)),
        auth_date=auth_date,
        username=str(username) if username else None,
    )


def _parse_json_object(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def mint_session_token(tg_id: int, *, now: int | None = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = base64.urlsafe_b64encode(
        json.dumps({"u": int(tg_id), "e": issued + TOKEN_TTL_SECONDS}, separators=(",", ":")).encode()
    ).decode("ascii")
    signature = _hash_of(_token_key(get_settings().telegram_bot_token), payload)
    return f"{payload}.{signature}"


def parse_session_token(token: str | None) -> int | None:
    """Telegram id из нашего подписанного cookie. None => credential невалиден."""
    if not token or token.count(".") != 1 or len(token) > 1024:
        return None
    payload, signature = token.split(".", 1)
    expected = _hash_of(_token_key(get_settings().telegram_bot_token), payload)
    if not hmac.compare_digest(expected, signature):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    user_id, expires = data.get("u"), data.get("e")
    if not isinstance(user_id, int) or not isinstance(expires, int):
        return None
    if expires < int(time.time()):
        return None
    return user_id
