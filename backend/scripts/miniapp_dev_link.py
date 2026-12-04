"""Ссылка для локального превью мини-аппа в обычном браузере.

Подпись делается тем токеном, который лежит в окружении (TELEGRAM_BOT_TOKEN), и
ничего не печатает кроме URL. Серверная проверка HMAC при этом остаётся единственной:
обхода вида «в dev пускаем без подписи» в коде нет.

Usage: python -m scripts.miniapp_dev_link --tg-id 8226464648 [--base http://localhost:8000/miniapp/]
"""

from __future__ import annotations

import argparse
import json
import time
from urllib.parse import quote, urlencode

from app.config import get_settings
from app.miniapp.auth import _hash_of, _secret_key


def build_init_data(
    *,
    tg_id: int,
    bot_token: str,
    username: str = "dev",
    auth_date: int | None = None,
) -> str:
    """initData, подписанный по спецификации Telegram: HMAC(HMAC("WebAppData", token), check_string)."""
    fields = {
        "auth_date": str(int(auth_date if auth_date is not None else time.time())),
        "query_id": "DEVLINK0",
        "user": json.dumps(
            {
                "id": int(tg_id),
                "first_name": "dev",
                "username": username,
                "language_code": "ru",
            },
            separators=(",", ":"),
        ),
        "version": "7.0",
    }
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    fields["hash"] = _hash_of(_secret_key(bot_token), check_string)
    return urlencode(fields)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tg-id", type=int, required=True, help="Telegram id, под которым открываем экран")
    parser.add_argument("--username", default="dev")
    parser.add_argument("--base", default="http://localhost:8000/miniapp/")
    parser.add_argument(
        "--hours",
        type=int,
        default=0,
        help="Отмотать auth_date на N часов НАЗАД для проверки окна (в будущее нельзя: сервер отклоняет auth_date позже now+60s)",
    )
    args = parser.parse_args(argv)

    token = get_settings().telegram_bot_token
    if not token:
        print("TELEGRAM_BOT_TOKEN пуст: подпись не построить.")
        return 1
    auth_date = int(time.time()) - args.hours * 3600
    raw = build_init_data(tg_id=args.tg_id, bot_token=token, username=args.username, auth_date=auth_date)
    base = args.base if args.base.endswith("/") else args.base + "/"
    # Ссылка целиком — одно значение параметра: без quote() браузер отрезал бы всё после первой &.
    print(f"{base}?init_data={quote(raw, safe='')}")
    print(
        "\nСсылка = credential: открывает экран под этим id до истечения окна auth_date. "
        "Не публиковать в чатах и логах. Работает только пока TELEGRAM_BOT_TOKEN не менялся."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
