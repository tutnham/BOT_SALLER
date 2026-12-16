"""Shadow Jev binding: client request lines → SKU from approved price list."""

from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.integrations.jev.client import get_jev_client
from app.integrations.jev.exceptions import JevError
from app.integrations.jev.prompts import BINDING_AMBIGUOUS, BINDING_NONE
from app.parsers.product_normalizer import attrs_match_score, extract_product_attrs
from app.services.jev_breaker_service import (
    allow_jev_request,
    note_jev_breaker_failure,
    note_jev_breaker_success,
)
from app.services.price_service import (
    ApprovedPriceListSnapshot,
    load_approved_price_list_snapshot,
)
from app.services.request_ai_decision_store import record_request_ai_decision


@dataclass(frozen=True)
class RequestSkuJevDecision:
    sku_key: str | None
    shadow: bool
    auto_applied: bool
    reason: str


def _heuristic_candidates(
    snap: ApprovedPriceListSnapshot,
    normalized: dict[str, Any],
) -> list[tuple[str, float]]:
    req_attrs = extract_product_attrs(
        " ".join(
            filter(
                None,
                [
                    str(normalized.get("model") or ""),
                    str(normalized.get("storage") or ""),
                    str(normalized.get("color") or ""),
                ],
            )
        )
    )
    scored: list[tuple[str, float]] = []
    for sku_key in snap.items_by_exact_sku:
        parts = sku_key.split("|")
        if len(parts) != 5:
            continue
        item_norm = {
            "model": parts[0],
            "storage": parts[1] or None,
            "color": parts[2] or None,
            "region": parts[3] or None,
            "sim": parts[4] or None,
        }
        score = float(attrs_match_score(req_attrs, item_norm))
        if score > 0:
            scored.append((sku_key, score))
    scored.sort(key=lambda row: row[1], reverse=True)
    return scored[:10]


def _binding_margin(probabilities: dict[str, Decimal]) -> float:
    ordered = sorted((float(value) for value in probabilities.values()), reverse=True)
    if not ordered:
        return 0.0
    second = ordered[1] if len(ordered) > 1 else 0.0
    return ordered[0] - second


async def maybe_bind_request_sku_with_jev(
    session: AsyncSession,
    *,
    source_line: str,
    normalized: dict[str, Any],
    snapshot: ApprovedPriceListSnapshot | None = None,
    request_id: int | None = None,
) -> RequestSkuJevDecision:
    """Heuristic shortlist, then Jev Choice+Noul when enabled; shadow audit always."""
    settings = get_settings()
    shadow = settings.jev_shadow_mode
    price_floor = Decimal("1") - settings.jev_price_threshold
    price_ceiling = settings.jev_price_threshold
    snap = snapshot or await load_approved_price_list_snapshot(session)
    if not snap.items_by_exact_sku:
        return RequestSkuJevDecision(None, shadow, False, "no_price_snapshot")

    candidates = _heuristic_candidates(snap, normalized)
    if not candidates:
        return RequestSkuJevDecision(None, shadow, False, "no_candidates")

    sku_keys = [sku for sku, _ in candidates]
    top_sku = candidates[0][0]

    if not settings.jev_enabled:
        return RequestSkuJevDecision(None, shadow, False, "jev_disabled")

    candidate_payload = [
        {"sku_key": sku, "title": (snap.items_by_exact_sku.get(sku) or {}).get("title") or sku}
        for sku in sku_keys
    ]

    if not allow_jev_request(settings):
        return RequestSkuJevDecision(None, shadow, False, "jev_breaker_open")

    started = time.monotonic()
    try:
        response = await get_jev_client().classify_request_sku_line(
            client_line=source_line,
            candidates=candidate_payload,
            correlation_id=f"request:{request_id or 0}",
        )
        await note_jev_breaker_success(settings)
    except JevError as exc:
        await note_jev_breaker_failure(settings)
        await record_request_ai_decision(
            session,
            request_id=request_id,
            source_line=source_line,
            sku_keys=sku_keys,
            model=settings.jev_model,
            shadow_mode=shadow,
            price_request_probability=None,
            chosen_sku_key=None,
            binding_confidence=None,
            recommended_action="fallback",
            actual_action="manual_review",
            reason_code="jev_provider_error",
            heuristic_top_sku=top_sku,
            error_code=type(exc).__name__,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        if settings.jev_fallback_to_existing_llm:
            return RequestSkuJevDecision(None, shadow, False, "jev_error_fallback")
        raise

    latency_ms = int((time.monotonic() - started) * 1000)
    price_prob = response.price_request_probability
    binding = response.binding_choice
    margin = _binding_margin(response.binding_probabilities)
    threshold = float(settings.jev_bind_threshold)
    margin_min = float(settings.jev_bind_margin)

    if price_prob <= price_floor:
        await record_request_ai_decision(
            session,
            request_id=request_id,
            source_line=source_line,
            sku_keys=sku_keys,
            model=response.model,
            shadow_mode=shadow,
            price_request_probability=price_prob,
            chosen_sku_key=None,
            binding_confidence=response.binding_confidence,
            recommended_action="ignore",
            actual_action="ignore",
            reason_code="not_price_request",
            heuristic_top_sku=top_sku,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            latency_ms=latency_ms,
        )
        return RequestSkuJevDecision(None, shadow, False, "not_price_request")

    if price_prob < price_ceiling:
        await record_request_ai_decision(
            session,
            request_id=request_id,
            source_line=source_line,
            sku_keys=sku_keys,
            model=response.model,
            shadow_mode=shadow,
            price_request_probability=price_prob,
            chosen_sku_key=binding if binding in sku_keys else None,
            binding_confidence=response.binding_confidence,
            recommended_action="review",
            actual_action="manual_review",
            reason_code="price_request_uncertain",
            heuristic_top_sku=top_sku,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            latency_ms=latency_ms,
        )
        return RequestSkuJevDecision(None, shadow, False, "manual_review")

    if binding == BINDING_NONE:
        await record_request_ai_decision(
            session,
            request_id=request_id,
            source_line=source_line,
            sku_keys=sku_keys,
            model=response.model,
            shadow_mode=shadow,
            price_request_probability=price_prob,
            chosen_sku_key=None,
            binding_confidence=response.binding_confidence,
            recommended_action="ignore",
            actual_action="ignore",
            reason_code="binding_none",
            heuristic_top_sku=top_sku,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            latency_ms=latency_ms,
        )
        return RequestSkuJevDecision(None, shadow, False, "binding_none")

    if binding == BINDING_AMBIGUOUS:
        await record_request_ai_decision(
            session,
            request_id=request_id,
            source_line=source_line,
            sku_keys=sku_keys,
            model=response.model,
            shadow_mode=shadow,
            price_request_probability=price_prob,
            chosen_sku_key=None,
            binding_confidence=response.binding_confidence,
            recommended_action="review",
            actual_action="manual_review",
            reason_code="binding_ambiguous",
            heuristic_top_sku=top_sku,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            latency_ms=latency_ms,
        )
        return RequestSkuJevDecision(None, shadow, False, "binding_ambiguous")

    auto_eligible = (
        binding in sku_keys
        and float(response.binding_confidence) >= threshold
        and margin >= margin_min
    )
    recommended = "auto_bind" if auto_eligible else "review"
    auto_applied = auto_eligible and not shadow
    actual = "auto_bind" if auto_applied else "manual_review"
    reason = "auto_jev" if auto_applied else "manual_review"

    await record_request_ai_decision(
        session,
        request_id=request_id,
        source_line=source_line,
        sku_keys=sku_keys,
        model=response.model,
        shadow_mode=shadow,
        price_request_probability=price_prob,
        chosen_sku_key=binding if binding in sku_keys else None,
        binding_confidence=response.binding_confidence,
        recommended_action=recommended,
        actual_action=actual,
        reason_code=reason,
        heuristic_top_sku=top_sku,
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        latency_ms=latency_ms,
    )
    logger.debug(
        "request_sku_jev line={} binding={} price_prob={} shadow={} auto={}",
        source_line[:80],
        binding,
        price_prob,
        shadow,
        auto_applied,
    )
    return RequestSkuJevDecision(
        binding if auto_applied and binding in sku_keys else None,
        shadow,
        auto_applied,
        reason,
    )