"""Persistence for Jev request-line SKU binding (shadow and auto)."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RequestAiDecision
from app.integrations.jev.prompts import (
    PROVIDER,
    REQUEST_SKU_PROMPT_VERSION,
    REQUEST_SKU_SCHEMA_VERSION,
)


def hash_request_line(line: str) -> str:
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


def hash_sku_candidates(sku_keys: list[str]) -> str:
    payload = json.dumps(sorted(sku_keys), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def record_request_ai_decision(
    session: AsyncSession,
    *,
    request_id: int | None,
    source_line: str,
    sku_keys: list[str],
    model: str,
    shadow_mode: bool,
    price_request_probability: Decimal | None,
    chosen_sku_key: str | None,
    binding_confidence: Decimal | None,
    recommended_action: str,
    actual_action: str,
    reason_code: str,
    heuristic_top_sku: str | None,
    error_code: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    latency_ms: int | None = None,
) -> RequestAiDecision:
    row = RequestAiDecision(
        request_id=request_id,
        source_line=source_line,
        provider=PROVIDER,
        model=model,
        schema_version=REQUEST_SKU_SCHEMA_VERSION,
        prompt_version=REQUEST_SKU_PROMPT_VERSION,
        input_hash=hash_request_line(source_line),
        candidate_set_hash=hash_sku_candidates(sku_keys),
        shadow_mode=shadow_mode,
        price_request_probability=price_request_probability,
        chosen_sku_key=chosen_sku_key,
        binding_confidence=binding_confidence,
        recommended_action=recommended_action,
        actual_action=actual_action,
        reason_code=reason_code,
        heuristic_top_sku=heuristic_top_sku,
        error_code=error_code,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        latency_ms=latency_ms,
    )
    session.add(row)
    await session.flush()
    return row