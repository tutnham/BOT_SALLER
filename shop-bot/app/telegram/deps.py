import hmac
from typing import Annotated

from fastapi import Header, HTTPException, status

from app.config import get_settings


def secrets_match(provided: str | None, expected: str) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8", "surrogateescape"),
        expected.encode("utf-8"),
    )


async def verify_telegram_secret_token(
    x_telegram_secret_token: Annotated[
        str | None, Header(alias="X-Telegram-Bot-Api-Secret-Token")
    ] = None,
) -> None:
    if secrets_match(x_telegram_secret_token, get_settings().webhook_secret):
        return
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_secret")
