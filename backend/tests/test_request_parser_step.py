"""После промаха прайса create_request может спросить парсер."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import app.services.request_service as request_service
from app.config import get_settings
from app.db.models import Employee
from app.services.parser_diagnostics import Reason
from app.services.price_service import PriceListLookup
from app.services.request_service import create_request
from tests.conftest import MockTelegramClient
from tests.miniapp_support import Spy


@pytest.fixture
def rfq_off_price_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "false")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    get_settings.cache_clear()


async def test_parser_step_skipped_when_auto_publish_off(
    db_session: AsyncSession,
    seed_employee: Employee,
    seed_group_chat_id: int,
    monkeypatch: pytest.MonkeyPatch,
    rfq_off_price_on: None,
) -> None:
    monkeypatch.setenv("AUTO_PUBLISH_FIRST_VALID_PRICE", "false")
    get_settings.cache_clear()
    Spy(False).install(monkeypatch, request_service, "publish_price_list_price_safe")
    parser_spy = Spy(("missing", ""))
    parser_spy.install(monkeypatch, request_service, "publish_parser_price_safe")

    async def lookup_miss(*_a, **_k):
        return PriceListLookup(match=None, reason=Reason("no_match"))

    monkeypatch.setattr(request_service, "lookup_approved_price_list", lookup_miss)
    telegram = MockTelegramClient()
    await create_request(
        db_session,
        group_chat_id=seed_group_chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        telegram=telegram,
        reply_chat_id=seed_group_chat_id,
    )
    assert len(parser_spy.calls) == 0


async def test_parser_step_runs_when_auto_publish_on(
    db_session: AsyncSession,
    seed_employee: Employee,
    seed_group_chat_id: int,
    monkeypatch: pytest.MonkeyPatch,
    rfq_off_price_on: None,
) -> None:
    monkeypatch.setenv("AUTO_PUBLISH_FIRST_VALID_PRICE", "true")
    get_settings.cache_clear()

    async def miss_price(*_a, **_k):
        return False

    monkeypatch.setattr(request_service, "publish_price_list_price_safe", miss_price)

    async def lookup_miss(*_a, **_k):
        return PriceListLookup(match=None, reason=Reason("no_match"))

    monkeypatch.setattr(request_service, "lookup_approved_price_list", lookup_miss)
    parser_spy = Spy(("missing", ""))
    parser_spy.install(monkeypatch, request_service, "publish_parser_price_safe")
    telegram = MockTelegramClient()
    await create_request(
        db_session,
        group_chat_id=seed_group_chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
        telegram=telegram,
        reply_chat_id=seed_group_chat_id,
    )
    assert len(parser_spy.calls) == 1