"""Сброс кнопки меню бота (убирает «Мини-приложение» в Telegram).

Один вызов setChatMenuButton(type=default) на стороне Bot API. Не требует MINIAPP_ENABLED.

Usage (из backend/, с .env):
    uv run python -m scripts.clear_bot_menu_button
"""

from __future__ import annotations

import asyncio
import sys

from app.telegram.client import get_telegram_client


async def _run() -> int:
    client = get_telegram_client()
    resetter = getattr(client, "reset_chat_menu_button", None)
    if resetter is None:
        print("Клиент Telegram не поддерживает reset_chat_menu_button.", file=sys.stderr)
        return 1
    await resetter()
    print("OK: кнопка меню сброшена на default (web_app убран).")
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()