"""Pytest fixtures: Postgres test DB, Alembic migrations, transactional sessions."""

from __future__ import annotations

import asyncio
import itertools
import os
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from collections.abc import AsyncGenerator, Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Force test secrets so host/CI env cannot desync hardcoded headers in tests.
os.environ["TELEGRAM_BOT_TOKEN"] = "test-bot-token"
os.environ["WEBHOOK_SECRET"] = "test-webhook-secret"
os.environ["TELEGRAM_WEBHOOK_SECRET_TOKEN"] = "test-telegram-webhook-secret"
os.environ["METRICS_TOKEN"] = "test-metrics-token"
os.environ["SCHEDULER_ENABLED"] = "false"
# Async rollout flags live in production .env; keep the suite hermetic.
# Tests that exercise the async path opt in via monkeypatch.setenv.
os.environ["WEBHOOK_ASYNC_ENABLED"] = "false"
os.environ["OUTBOX_DELIVERY_ENABLED"] = "false"
os.environ["PRICE_PUBLISH_VIA_OUTBOX"] = "false"
# Production mode: prices from approved list only (RFQ removed).
os.environ["SUPPLIER_RFQ_ENABLED"] = "false"
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://zakupki:changeme@127.0.0.1:5432/zakupki",
)
os.environ["PRICE_APPROVAL_CHAT_ID"] = "-1001111111111"
os.environ["PRICE_APPROVAL_CHAT_IDS"] = "-1001111111111"
os.environ["PRICE_PUBLISH_CHAT_IDS"] = "-1002222222222"
os.environ.setdefault("PARSER_API_TOKEN", "test-parser-token")
os.environ.setdefault("DEFAULT_MARKUP", "500")
os.environ.setdefault("SUPPLIER_REPLY_MAX_AGE_HOURS", "48")

from app.config import get_settings  # noqa: E402


@pytest.fixture
def supplier_single_candidate_auto_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable production-like single-candidate auto-bind only in tests that opt in."""
    monkeypatch.setenv("SUPPLIER_SINGLE_CANDIDATE_AUTO_BIND_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def channel_price_flags_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Проекция ``channel_sku_prices`` и оффер по заявке — только в opted-in тестах."""
    monkeypatch.setenv("CHANNEL_SKU_PRICE_PROJECTION_ENABLED", "true")
    monkeypatch.setenv("CHANNEL_PRICE_OFFER_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def rfq_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Режим «цены только из прайсов»: мгновенный ответ включён."""
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Generator[None, None, None]:
    """monkeypatch.setenv + cache_clear в одном тесте не должен жить в следующем."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _reset_jev_breaker() -> Generator[None, None, None]:
    """Breaker state is per-process; keep tests independent of each other."""
    from app.services.jev_breaker_service import reset_jev_breaker

    reset_jev_breaker()
    yield
    reset_jev_breaker()

from app.db.models import (  # noqa: E402
    ClientGroup,
    Employee,
    MarkupRule,
    MessageOut,
    Owner,
    ProductCategory,
    Supplier,
    SupplierCategory,
    SupplierChat,
    SupplierChatType,
)
from app.db.session import get_db  # noqa: E402
from app.llm.client import set_llm_client  # noqa: E402
from app.main import app  # noqa: E402
from app.telegram.client import set_telegram_client  # noqa: E402

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WEBHOOK_SECRET = "test-webhook-secret"
TELEGRAM_WEBHOOK_SECRET_TOKEN = "test-telegram-webhook-secret"
PRICE_APPROVAL_CHAT_ID = -1001111111111
PRICE_PUBLISH_CHAT_ID = -1002222222222
_TG_UPDATE_IDS = itertools.count(50_000_000)


def next_tg_update_id() -> int:
    """Monotonic Telegram update_id so leaked update_log rows cannot collide."""
    return next(_TG_UPDATE_IDS)


async def load_supplier_outbound(
    session: AsyncSession,
    *,
    request_id: int,
    supplier_id: int,
) -> MessageOut:
    from sqlalchemy import select

    outbound = await session.scalar(
        select(MessageOut).where(
            MessageOut.request_id == request_id,
            MessageOut.supplier_id == supplier_id,
        )
    )
    assert outbound is not None
    assert outbound.tg_message_id is not None
    return outbound


class MockTelegramClient:
    """Records outbound messages; returns monotonic fake message ids."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str, dict[str, Any] | None]] = []
        self.parse_modes: list[str | None] = []
        self.business_connection_ids: list[str | None] = []
        self.answer_callbacks: list[tuple[str, str | None, bool]] = []
        self.edited: list[tuple[int, int, str, dict[str, Any] | None]] = []
        self.commands: list[tuple[list[dict[str, str]], dict[str, Any] | None]] = []
        self.fail_edit = False
        self.chats: dict[int, dict[str, Any]] = {}
        self.ephemeral_message_parameters: list[dict[str, Any] | None] = []
        self.deleted: list[tuple[int, int]] = []
        self._next_id = 9000

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        business_connection_id: str | None = None,
        ephemeral_message_parameters: dict[str, Any] | None = None,
    ) -> int:
        self._next_id += 1
        self.sent.append((chat_id, text, reply_markup))
        self.parse_modes.append(parse_mode)
        self.business_connection_ids.append(business_connection_id)
        self.ephemeral_message_parameters.append(ephemeral_message_parameters)
        return self._next_id

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        self.deleted.append((int(chat_id), int(message_id)))

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        self.answer_callbacks.append((callback_query_id, text, show_alert))

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        ephemeral_message_id: int | None = None,
        receiver_user_id: int | None = None,
    ) -> None:
        if self.fail_edit:
            raise RuntimeError("edit failed")
        target = int(ephemeral_message_id or message_id)
        self.edited.append((chat_id, target, text, reply_markup))

    async def set_my_commands(
        self,
        commands: list[dict[str, str]],
        *,
        scope: dict[str, Any] | None = None,
    ) -> None:
        self.commands.append((commands, scope))

    def set_chat(self, chat_id: int, info: dict[str, Any]) -> None:
        self.chats[chat_id] = info

    async def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        return self.chats.get(chat_id)


class MockLLMClient:
    """Mock LLM client with configurable handlers and call counters."""

    def __init__(self) -> None:
        self.parse_calls = 0
        self.normalize_calls = 0
        self.price_calls = 0
        self.report_calls = 0
        self.classify_product_calls = 0
        self.classify_supplier_reply_calls = 0
        self.classify_product_result = {"category": "unknown", "confidence": 0.0}
        self.classify_supplier_reply_result = {
            "related": False,
            "request_id": None,
            "price": None,
            "currency": None,
            "confidence": 0.0,
        }
        self.parse_result = {
            "available": None,
            "qty": None,
            "price": None,
            "min_sale_price": None,
            "condition": None,
            "note": None,
            "confidence": 0.0,
        }
        self.normalize_result = {
            "model": "",
            "storage": None,
            "color": None,
            "region": None,
            "sim": None,
            "qty": None,
            "condition": None,
            "confidence": 0.0,
        }
        self.price_result = {
            "items": [
                {
                    "model": "iPhone 15",
                    "storage": "256GB",
                    "color": "Black",
                    "region": None,
                    "sim": None,
                    "condition": None,
                    "price": 70000,
                    "currency": "RUB",
                    "confidence": 0.95,
                }
            ]
        }
        self.report_result = "<b>Отчет</b>"
        self.raise_parse: Exception | None = None
        self.raise_normalize: Exception | None = None
        self.raise_price: Exception | None = None
        self.raise_report: Exception | None = None

    async def parse_supplier_reply(self, raw_text: str):
        from app.llm.schemas import ParsedSupplierReply

        self.parse_calls += 1
        if self.raise_parse is not None:
            raise self.raise_parse
        return ParsedSupplierReply.model_validate(self.parse_result)

    async def normalize_request(self, raw_text: str):
        from app.llm.schemas import NormalizedRequest

        self.normalize_calls += 1
        if self.raise_normalize is not None:
            raise self.raise_normalize
        return NormalizedRequest.model_validate(self.normalize_result)

    async def parse_price_list(self, raw_text: str):
        from app.llm.schemas import validate_price_list_payload

        self.price_calls += 1
        if self.raise_price is not None:
            raise self.raise_price
        return validate_price_list_payload(self.price_result)

    async def format_report(self, metrics: dict):
        self.report_calls += 1
        if self.raise_report is not None:
            raise self.raise_report
        return self.report_result

    async def classify_product(self, raw_text: str):
        from app.llm.schemas import ProductClassification

        self.classify_product_calls += 1
        return ProductClassification.model_validate(self.classify_product_result)

    async def classify_supplier_reply(self, raw_text: str, candidates: list):
        from app.llm.schemas import SupplierReplyBinding

        self.classify_supplier_reply_calls += 1
        return SupplierReplyBinding.model_validate(self.classify_supplier_reply_result)


@pytest.fixture
def webhook_headers() -> dict[str, str]:
    return {
        "X-Telegram-Bot-Api-Secret-Token": TELEGRAM_WEBHOOK_SECRET_TOKEN
    }


@pytest.fixture
def job_webhook_headers() -> dict[str, str]:
    return {"X-Webhook-Secret": WEBHOOK_SECRET}


_userbot_price_sends: list[tuple[int, str]] = []


@pytest.fixture
def userbot_price_sends() -> list[tuple[int, str]]:
    """Публикации утверждённого прайса через userbot (не Bot API)."""
    return _userbot_price_sends


def price_publish_sent(
    chat_id: int,
    *,
    mock_telegram: MockTelegramClient,
    userbot_price_sends: list[tuple[int, str]],
) -> list[str]:
    texts = [text for cid, text, _ in mock_telegram.sent if cid == chat_id]
    texts.extend(text for cid, text in userbot_price_sends if cid == chat_id)
    return texts


@pytest.fixture(autouse=True)
def _stub_userbot_price_publish(monkeypatch: pytest.MonkeyPatch) -> None:
    """Утверждение прайса в тестах не ходит в tg-runtime."""

    _userbot_price_sends.clear()

    async def _send(chat_id: int, text: str, *, dedupe_key: str | None = None) -> int:
        _userbot_price_sends.append((int(chat_id), text))
        return 1

    monkeypatch.setattr("app.services.parser_client.send_price_as_userbot", _send)


@pytest.fixture
def mock_telegram() -> MockTelegramClient:
    return MockTelegramClient()


@pytest.fixture
def mock_llm() -> MockLLMClient:
    return MockLLMClient()


@pytest.fixture
def seed_group_chat_id() -> int:
    return -1001234567890


@pytest.fixture
def seed_employee_telegram_id() -> int:
    return 100100100


@pytest_asyncio.fixture
async def seed_client_group(
    db_session: AsyncSession,
    seed_group_chat_id: int,
) -> ClientGroup:
    group = ClientGroup(
        chat_id=seed_group_chat_id,
        title="Test Client Group",
        active=True,
    )
    db_session.add(group)
    await db_session.flush()
    return group


@pytest_asyncio.fixture
async def seed_employee(
    db_session: AsyncSession,
    seed_employee_telegram_id: int,
) -> Employee:
    employee = Employee(
        telegram_id=seed_employee_telegram_id,
        name="Test Employee",
        active=True,
    )
    db_session.add(employee)
    await db_session.flush()
    return employee


@pytest_asyncio.fixture
async def seed_suppliers(db_session: AsyncSession) -> list[Supplier]:
    suppliers = [
        Supplier(
            telegram_id=200200201,
            name="Supplier One",
            active=True,
            dm_ok=True,
        ),
        Supplier(
            telegram_id=200200202,
            name="Supplier Two",
            active=True,
            dm_ok=True,
        ),
        Supplier(
            telegram_id=200200203,
            name="Supplier Inactive",
            active=False,
            dm_ok=True,
        ),
        Supplier(
            telegram_id=200200204,
            name="Supplier No DM",
            active=True,
            dm_ok=False,
        ),
    ]
    db_session.add_all(suppliers)
    await db_session.flush()
    for supplier in suppliers:
        if (
            supplier.telegram_id is None
            or not supplier.active
            or not supplier.dm_ok
        ):
            continue
        db_session.add(
            SupplierChat(
                supplier_id=supplier.id,
                chat_id=supplier.telegram_id,
                chat_type=SupplierChatType.private,
                active=True,
                is_default=True,
            )
        )
    for supplier in suppliers:
        for category in ProductCategory:
            db_session.add(
                SupplierCategory(
                    supplier_id=supplier.id,
                    category=category.value,
                )
            )
    await db_session.flush()
    return suppliers


@pytest_asyncio.fixture
async def seed_owner(db_session: AsyncSession) -> Owner:
    owner = Owner(telegram_id=300300300, name="Test Owner", dm_ok=True)
    db_session.add(owner)
    await db_session.flush()
    return owner


@pytest_asyncio.fixture
async def seed_channel_supplier(db_session: AsyncSession) -> Supplier:
    supplier = Supplier(
        telegram_id=200200299,
        name="Channel Supplier",
        active=True,
        dm_ok=True,
        price_channel_id=-1005555555555,
        price_channel_username="@channel_prices",
        last_price_sync_at=None,
    )
    db_session.add(supplier)
    await db_session.flush()
    return supplier


@pytest_asyncio.fixture
async def seed_markup_rules(db_session: AsyncSession) -> list[MarkupRule]:
    from sqlalchemy import select

    from app.services.markup_service import seed_markup_rule_rows

    result = await db_session.execute(
        select(MarkupRule).where(MarkupRule.model_pattern.isnot(None))
    )
    existing = list(result.scalars().all())
    if existing:
        return existing
    rules = seed_markup_rule_rows()
    db_session.add_all(rules)
    await db_session.flush()
    return rules


@pytest.fixture
def seed_supplier_count() -> int:
    """Eligible suppliers: active + telegram_id + dm_ok."""
    return 2


@pytest_asyncio.fixture
async def webhook_client(
    db_session: AsyncSession,
    mock_telegram: MockTelegramClient,
    mock_llm: MockLLMClient,
    seed_employee: Employee,
    seed_suppliers: list[Supplier],
    seed_client_group: ClientGroup,
) -> AsyncGenerator[AsyncClient, None]:
    """HTTP client with DB session override and mocked Telegram."""
    assert seed_client_group.active is True

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    set_telegram_client(mock_telegram)
    set_llm_client(mock_llm)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
    set_telegram_client(None)
    set_llm_client(None)


def _admin_and_test_urls(database_url: str) -> tuple[str, str]:
    """Derive admin URL (postgres db) and test DB URL (zakupki_test)."""
    parsed = urlparse(database_url)
    admin_url = urlunparse(parsed._replace(path="/postgres"))
    test_url = urlunparse(parsed._replace(path="/zakupki_test"))
    return admin_url, test_url


async def _ensure_test_database(admin_url: str, test_db_name: str = "zakupki_test") -> None:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            exists = await conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": test_db_name},
            )
            if exists.scalar_one_or_none() is None:
                await conn.execute(text(f'CREATE DATABASE "{test_db_name}"'))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def test_database_url() -> Generator[str, None, None]:
    base_url = os.environ.get(
        "TEST_DATABASE_URL",
        os.environ.get(
            "DATABASE_URL",
            "postgresql+asyncpg://zakupki:changeme@127.0.0.1:5432/zakupki",
        ),
    )
    admin_url, test_url = _admin_and_test_urls(base_url)

    import asyncio

    asyncio.run(_ensure_test_database(admin_url))

    os.environ["DATABASE_URL"] = test_url
    get_settings.cache_clear()
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "app" / "migrations"))
    try:
        command.downgrade(cfg, "base")
    except Exception:
        pass
    command.upgrade(cfg, "head")

    yield test_url

    get_settings.cache_clear()


@pytest_asyncio.fixture
async def engine(test_database_url: str) -> AsyncGenerator[AsyncEngine, None]:
    """
    Function-scoped engine with NullPool.

    Avoids asyncpg 'Future attached to a different loop' when pytest-asyncio
    creates a new event loop per test.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.db import session as session_mod

    eng = create_async_engine(test_database_url, poolclass=NullPool)
    session_mod._engine = eng
    session_mod._session_factory = async_sessionmaker(
        eng, class_=AsyncSession, expire_on_commit=False
    )
    yield eng
    await eng.dispose()
    session_mod._engine = None
    session_mod._session_factory = None


@pytest_asyncio.fixture
async def db_session(engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """Rollback after each test; handler ``commit()`` only releases a SAVEPOINT."""
    async with engine.connect() as conn:
        trans = await conn.begin()
        await conn.begin_nested()
        session = AsyncSession(bind=conn, expire_on_commit=False)
        await session.execute(text("DELETE FROM update_log"))
        await session.flush()

        @event.listens_for(session.sync_session, "after_transaction_end")
        def _restart_savepoint(sync_session, transaction) -> None:  # noqa: ARG001
            if conn.closed:
                return
            if not conn.in_nested_transaction() and conn.sync_connection is not None:
                conn.sync_connection.begin_nested()

        try:
            yield session
        finally:
            await session.close()
            await trans.rollback()


@pytest_asyncio.fixture
async def client(engine: AsyncEngine) -> AsyncGenerator[AsyncClient, None]:
    """HTTP client against the FastAPI app (DB engine already pointed at test DB)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
