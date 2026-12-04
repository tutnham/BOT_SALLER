"""Помощники тестов мини-аппа: подпись initData и HTTP-клиент с сессией.

Эксперимент, не основной продукт: файл удаляется вместе с остальными
``tests/test_miniapp_*.py`` (реестр — ``docs/MINIAPP_EXPERIMENT.md``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    ClientGroupAssignment,
    Quote,
    QuoteSource,
    Request,
    RequestStatus,
)
from app.db.session import get_db
from app.main import app
from app.telegram.client import set_telegram_client
from tests.conftest import MockTelegramClient

BOT_TOKEN = "test-bot-token"  # значение из tests/conftest.py
OWNER_TG_ID = 300300300  # seed_owner
EMPLOYEE_TG_ID = 100100100  # seed_employee
STRANGER_TG_ID = 999999999
INACTIVE_EMPLOYEE_TG_ID = 100100101


def secret_key(bot_token: str = BOT_TOKEN) -> bytes:
    """Порядок из https://core.telegram.org/bots/webapps: key="WebAppData"."""
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def sign(check_string: str, bot_token: str = BOT_TOKEN) -> str:
    return hmac.new(secret_key(bot_token), check_string.encode("utf-8"), hashlib.sha256).hexdigest()


def init_data(
    tg_id: int,
    *,
    bot_token: str = BOT_TOKEN,
    auth_date: int | None = None,
    username: str | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    """Строка initData ровно в том виде, в котором её отдаёт Telegram.WebApp."""
    user: dict[str, Any] = {"id": tg_id, "first_name": "Test", "language_code": "ru"}
    if username:
        user["username"] = username
    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAH1lRJK",
        "user": json.dumps(user, separators=(",", ":")),
    }
    fields.update(extra or {})
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    return urlencode({**fields, "hash": sign(check_string, bot_token)})


def tampered(init_data_value: str) -> str:
    """Меняем id пользователя, оставляя прежний hash — подпись обязана не сойтись."""
    payload, _, digest = init_data_value.partition("&hash=")
    other, _, rest = payload.partition("id=")
    tail = rest.partition("&")[2]
    return f"{other}id=777000{tail}&hash={digest}"


def bot_token() -> str:
    return str(get_settings().telegram_bot_token)


@pytest.fixture
def miniapp_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dark-launch выключен: без этой кнопки все маршруты дают 403."""
    monkeypatch.setenv("MINIAPP_ENABLED", "true")
    monkeypatch.setenv("MINIAPP_COOKIE_SECURE", "false")  # http в ASGITransport
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest_asyncio.fixture
async def miniapp_client(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[AsyncClient, None]:
    """Тот же контур, что у webhook_client: живой тестовый БД и mock Telegram."""
    monkeypatch.setenv("MINIAPP_ENABLED", "true")
    monkeypatch.setenv("MINIAPP_COOKIE_SECURE", "false")  # http в ASGITransport
    get_settings.cache_clear()

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    set_telegram_client(mock_telegram)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    set_telegram_client(None)


async def assign_group(
    session: AsyncSession, employee_id: int, client_group_id: int
) -> ClientGroupAssignment:
    """Явное назначение группы; создание заявки само по себе прав не выдаёт."""
    assignment = ClientGroupAssignment(
        employee_id=employee_id, client_group_id=client_group_id
    )
    session.add(assignment)
    await session.flush()
    return assignment


async def make_request(
    session: AsyncSession,
    *,
    employee_id: int,
    group_chat_id: int = -1001234567890,
    status: RequestStatus = RequestStatus.priced,
    source_text: str = "iPhone 17 256GB",
    canonical_sku_key: str | None = "apple|iphone 17|256 gb",
) -> Request:
    request = Request(
        group_chat_id=group_chat_id,
        employee_id=employee_id,
        source_text=source_text,
        normalized_json={"model": "iPhone 17", "storage": "256GB"},
        canonical_sku_key=canonical_sku_key,
        status=status,
    )
    session.add(request)
    await session.flush()
    return request


async def make_quote(
    session: AsyncSession,
    *,
    request_id: int,
    supplier_id: int,
    price: Decimal = Decimal("85000.00"),
    source: QuoteSource = QuoteSource.llm,
    confidence: float | None = 0.9,
    qty: int | None = 1,
) -> Quote:
    quote = Quote(
        request_id=request_id,
        supplier_id=supplier_id,
        price_initial=price,
        source=source,
        confidence=confidence,
        qty=qty,
        available=True,
    )
    session.add(quote)
    await session.flush()
    return quote


def money_keys(payload: Any, *, path: str = "$") -> list[str]:
    """Поля с деньгами обязаны быть строками: float в контракте недопустим."""
    offenders: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            here = f"{path}.{key}"
            if _is_money_key(key) and not isinstance(value, str | type(None)):
                offenders.append(here)
            offenders.extend(money_keys(value, path=here))
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            offenders.extend(money_keys(value, path=f"{path}[{index}]"))
    return offenders


def _is_money_key(key: str) -> bool:
    return any(
        token in key
        for token in ("price", "markup", "amount", "cost", "budget")
    )


_PASS_THROUGH = object()


class Spy:
    """Запись вызовов сервисов: маршруты обязаны вызывать существующий код, а не свою копию."""

    def __init__(self, result: Any = None) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> Spy:
        target = self
        original = getattr(owner, name)

        async def fake(*args: Any, **kwargs: Any) -> Any:
            target.calls.append({"args": args, "kwargs": kwargs})
            if target.result is _PASS_THROUGH:
                return await original(*args, **kwargs)
            return target.result

        monkeypatch.setattr(owner, name, fake)
        return target


def spy_through(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> Spy:
    """Шпион, который ещё и вызывает оригинал: проверяем факт вызова, не ломая поведение."""
    return Spy(_PASS_THROUGH).install(monkeypatch, owner, name)


async def login(client: AsyncClient, tg_id: int) -> dict[str, Any]:
    response = await client.post("/miniapp/session", json={"init_data": init_data(tg_id)})
    assert response.status_code == 200, response.text
    return response.json()
