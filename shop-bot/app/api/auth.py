"""Проверка Telegram.WebApp.initData.

Ключ: HMAC_SHA256(key="WebAppData", msg=bot_token). Обратный порядок не проходит на клиенте.
https://core.telegram.org/bots/webapps
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

from fastapi import Header, HTTPException, status

from app.config import get_settings

INIT_DATA_HEADER = "X-Telegram-Init-Data"
_SECRET_INFO = b"WebAppData"
_MAX_BYTES = 8192
_MAX_AGE_SECONDS = 24 * 3600
_MAX_FUTURE_SECONDS = 60


@dataclass(frozen=True)
class InitData:
    tg_id: int
    auth_date: int
    username: str | None = None
    first_name: str | None = None


def _secret_key(bot_token: str) -> bytes:
    return hmac.new(_SECRET_INFO, bot_token.encode("utf-8"), hashlib.sha256).digest()


def verify_init_data(raw: str | None, *, bot_token: str, now: int | None = None) -> InitData | None:
    if not raw or len(raw) > _MAX_BYTES:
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
    moment = int(time.time() if now is None else now)
    if moment - auth_date > _MAX_AGE_SECONDS or auth_date - moment > _MAX_FUTURE_SECONDS:
        return None
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields) if key != "hash")
    expected = hmac.new(_secret_key(bot_token), check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, provided_hash):
        return None
    user = _parse_object(fields.get("user"))
    raw_id = user.get("id") if user else fields.get("id")
    if raw_id is None or not str(raw_id).isdigit():
        return None
    username = user.get("username") if user else None
    first_name = user.get("first_name") if user else None
    return InitData(
        tg_id=int(str(raw_id)),
        auth_date=auth_date,
        username=str(username) if username else None,
        first_name=str(first_name) if first_name else None,
    )


def _parse_object(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


async def require_init_data(
    x_telegram_init_data: str | None = Header(default=None, alias=INIT_DATA_HEADER),
) -> InitData:
    identity = verify_init_data(x_telegram_init_data, bot_token=get_settings().shop_bot_token)
    if identity is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid_init_data")
    return identity
