"""Truth table for request-line SKU binding via Jev (mocked provider)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Request, RequestStatus
from app.integrations.jev.client import set_jev_client
from app.integrations.jev.models import JevRequestSkuResponse
from app.services.request_sku_jev_service import maybe_bind_request_sku_with_jev
from tests.test_price_list_instant_answer import DRAFT_SKU, _approved_draft


@pytest.fixture
def jev_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JEV_ENABLED", "true")
    monkeypatch.setenv("JEV_SHADOW_MODE", "true")
    monkeypatch.setenv("JEV_API_KEY", "test-jev-key")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _request_row(db_session: AsyncSession, employee_id: int) -> Request:
    row = Request(
        group_chat_id=-1001,
        employee_id=employee_id,
        source_text="iPhone 15 256 black",
        status=RequestStatus.open,
    )
    db_session.add(row)
    await db_session.flush()
    return row


@pytest.mark.asyncio
async def test_shadow_records_decision_without_auto_apply(
    db_session: AsyncSession,
    seed_employee,
    jev_on: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    mock = AsyncMock()
    mock.classify_request_sku_line.return_value = JevRequestSkuResponse(
        model="jev-test",
        price_request_probability=Decimal("0.95"),
        binding_choice=DRAFT_SKU,
        binding_probabilities={
            DRAFT_SKU: Decimal("0.96"),
            "other|x|y||": Decimal("0.02"),
        },
        binding_confidence=Decimal("0.96"),
    )
    set_jev_client(mock)
    try:
        decision = await maybe_bind_request_sku_with_jev(
            db_session,
            source_line="iPhone 15 256 black",
            normalized={"model": "iPhone 15", "storage": "256GB", "color": "Black"},
            request_id=request.id,
        )
        assert decision.auto_applied is False
        assert decision.sku_key is None
        assert decision.shadow is True
    finally:
        set_jev_client(None)


@pytest.mark.asyncio
async def test_low_noul_ignores_line(
    db_session: AsyncSession,
    seed_employee,
    jev_on: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    mock = AsyncMock()
    mock.classify_request_sku_line.return_value = JevRequestSkuResponse(
        model="jev-test",
        price_request_probability=Decimal("0.1"),
        binding_choice=DRAFT_SKU,
        binding_probabilities={DRAFT_SKU: Decimal("0.5")},
        binding_confidence=Decimal("0.5"),
    )
    set_jev_client(mock)
    try:
        decision = await maybe_bind_request_sku_with_jev(
            db_session,
            source_line="iPhone 15 256 black",
            normalized={"model": "iPhone 15", "storage": "256GB", "color": "Black"},
            request_id=request.id,
        )
        assert decision.reason == "not_price_request"
        assert decision.sku_key is None
    finally:
        set_jev_client(None)


@pytest.mark.asyncio
async def test_provider_error_fails_closed_to_manual(
    db_session: AsyncSession,
    seed_employee,
    jev_on: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    from app.integrations.jev.exceptions import JevUnavailable

    mock = AsyncMock()
    mock.classify_request_sku_line.side_effect = JevUnavailable()
    set_jev_client(mock)
    try:
        decision = await maybe_bind_request_sku_with_jev(
            db_session,
            source_line="iPhone 15 256 black",
            normalized={"model": "iPhone 15", "storage": "256GB", "color": "Black"},
            request_id=request.id,
        )
        assert decision.auto_applied is False
        assert decision.reason == "jev_error_fallback"
    finally:
        set_jev_client(None)