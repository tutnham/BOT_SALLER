"""Truth table for request-line SKU binding via Jev (mocked provider)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Request, RequestAiDecision, RequestStatus
from app.integrations.jev.client import _parse_request_sku_success, set_jev_client
from app.integrations.jev.models import JevRequestSkuResponse
from app.integrations.jev.prompts import (
    BINDING_AMBIGUOUS,
    BINDING_NONE,
    build_request_sku_questions,
)
from app.services.jev_shadow_eval import summarize_request_bindings
from app.services.price_service import ApprovedPriceListSnapshot
from app.services.request_ai_decision_store import hash_sku_candidates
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


@pytest.fixture
def jev_live(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JEV_ENABLED", "true")
    monkeypatch.setenv("JEV_SHADOW_MODE", "false")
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


async def _latest_decision(
    db_session: AsyncSession, request_id: int
) -> RequestAiDecision:
    row = await db_session.scalar(
        select(RequestAiDecision)
        .where(RequestAiDecision.request_id == request_id)
        .order_by(RequestAiDecision.id.desc())
        .limit(1)
    )
    assert row is not None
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
        audit = await _latest_decision(db_session, request.id)
        assert audit.chosen_sku_key == DRAFT_SKU
        assert audit.reason_code == "manual_review"
        assert audit.shadow_mode is True
        assert audit.candidate_set_hash == hash_sku_candidates([DRAFT_SKU])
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
        price_request_probability=Decimal("0.05"),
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


def test_build_request_sku_questions_includes_none_ambiguous_and_title() -> None:
    sku = DRAFT_SKU
    questions = build_request_sku_questions(
        [{"sku_key": sku, "title": "iPhone 15 256 Black"}]
    )
    criteria = questions["sku_binding"]["criteria"]
    assert BINDING_NONE in criteria
    assert BINDING_AMBIGUOUS in criteria
    assert "Title: iPhone 15 256 Black" in criteria[sku]


def test_parse_request_sku_success_accepts_none_choice() -> None:
    sku = DRAFT_SKU
    parsed = _parse_request_sku_success(
        {
            "model": "jev-test",
            "answers": {
                "is_price_request": {"noul": 0.02},
                "sku_binding": {
                    "choice": BINDING_NONE,
                    "probabilities": {BINDING_NONE: 0.9, sku: 0.1},
                    "confidence": 0.9,
                },
            },
        },
        {sku},
    )
    assert parsed.binding_choice == BINDING_NONE


@pytest.mark.asyncio
async def test_binding_none_on_price_band_ignores(
    db_session: AsyncSession,
    seed_employee,
    jev_on: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    mock = AsyncMock()
    mock.classify_request_sku_line.return_value = JevRequestSkuResponse(
        model="jev-test",
        price_request_probability=Decimal("0.96"),
        binding_choice=BINDING_NONE,
        binding_probabilities={BINDING_NONE: Decimal("0.9"), DRAFT_SKU: Decimal("0.05")},
        binding_confidence=Decimal("0.9"),
    )
    set_jev_client(mock)
    try:
        decision = await maybe_bind_request_sku_with_jev(
            db_session,
            source_line="добрый день",
            normalized={"model": "iPhone 15", "storage": "256GB", "color": "Black"},
            request_id=request.id,
        )
        assert decision.auto_applied is False
        assert decision.reason == "binding_none"
        audit = await _latest_decision(db_session, request.id)
        assert audit.reason_code == "binding_none"
        assert audit.chosen_sku_key is None
    finally:
        set_jev_client(None)


@pytest.mark.asyncio
async def test_binding_ambiguous_manual_review(
    db_session: AsyncSession,
    seed_employee,
    jev_on: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    mock = AsyncMock()
    mock.classify_request_sku_line.return_value = JevRequestSkuResponse(
        model="jev-test",
        price_request_probability=Decimal("0.96"),
        binding_choice=BINDING_AMBIGUOUS,
        binding_probabilities={
            BINDING_AMBIGUOUS: Decimal("0.5"),
            DRAFT_SKU: Decimal("0.45"),
        },
        binding_confidence=Decimal("0.96"),
    )
    set_jev_client(mock)
    try:
        decision = await maybe_bind_request_sku_with_jev(
            db_session,
            source_line="iPhone 15 256",
            normalized={"model": "iPhone 15", "storage": "256GB", "color": "Black"},
            request_id=request.id,
        )
        assert decision.auto_applied is False
        assert decision.reason == "binding_ambiguous"
    finally:
        set_jev_client(None)


@pytest.mark.asyncio
async def test_early_return_uses_shadow_setting(
    db_session: AsyncSession,
    seed_employee,
    jev_live: None,
) -> None:
    decision = await maybe_bind_request_sku_with_jev(
        db_session,
        source_line="test",
        normalized={},
        snapshot=ApprovedPriceListSnapshot.empty(),
        request_id=None,
    )
    assert decision.shadow is False
    assert decision.reason == "no_price_snapshot"


@pytest.mark.asyncio
async def test_auto_applied_when_shadow_off_and_thresholds_met(
    db_session: AsyncSession,
    seed_employee,
    jev_live: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    mock = AsyncMock()
    mock.classify_request_sku_line.return_value = JevRequestSkuResponse(
        model="jev-test",
        price_request_probability=Decimal("0.96"),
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
        assert decision.auto_applied is True
        assert decision.sku_key == DRAFT_SKU
        audit = await _latest_decision(db_session, request.id)
        assert audit.actual_action == "auto_bind"
        assert audit.reason_code == "auto_jev"
        assert audit.shadow_mode is False
    finally:
        set_jev_client(None)


@pytest.mark.asyncio
async def test_low_margin_manual_review(
    db_session: AsyncSession,
    seed_employee,
    jev_live: None,
) -> None:
    await _approved_draft(db_session)
    request = await _request_row(db_session, seed_employee.id)
    mock = AsyncMock()
    mock.classify_request_sku_line.return_value = JevRequestSkuResponse(
        model="jev-test",
        price_request_probability=Decimal("0.96"),
        binding_choice=DRAFT_SKU,
        binding_probabilities={
            DRAFT_SKU: Decimal("0.55"),
            "other|x|y||": Decimal("0.50"),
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
        assert decision.reason == "manual_review"
    finally:
        set_jev_client(None)


def test_summarize_request_bindings_promotion_gate_service() -> None:
    def row(action: str) -> SimpleNamespace:
        return SimpleNamespace(
            recommended_action=action,
            error_code=None,
            reason_code="x",
            latency_ms=None,
            input_tokens=None,
            output_tokens=None,
        )

    many = [row("auto_bind") for _ in range(95)]
    many.extend(row("review") for _ in range(1000 - 95))
    assert summarize_request_bindings(many)["promotion_ready_95_on_100"] is False

    hundred = [row("auto_bind") for _ in range(95)]
    hundred.extend(row("review") for _ in range(5))
    assert summarize_request_bindings(hundred)["promotion_ready_95_on_100"] is True