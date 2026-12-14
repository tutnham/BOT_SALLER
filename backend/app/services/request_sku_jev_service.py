"""Shadow Jev binding: client request lines → SKU from approved price list."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services.price_service import (
    ApprovedPriceListSnapshot,
    load_approved_price_list_snapshot,
)
from app.parsers.product_normalizer import attrs_match_score, extract_product_attrs


@dataclass(frozen=True)
class RequestSkuJevDecision:
    sku_key: str | None
    shadow: bool
    auto_applied: bool
    reason: str


async def maybe_bind_request_sku_with_jev(
    session: AsyncSession,
    *,
    source_line: str,
    normalized: dict[str, Any],
    snapshot: ApprovedPriceListSnapshot | None = None,
) -> RequestSkuJevDecision:
    """Score top candidates, optional future Jev batch; shadow mode by default."""
    settings = get_settings()
    if not settings.jev_enabled:
        return RequestSkuJevDecision(None, True, False, "jev_disabled")

    snap = snapshot or await load_approved_price_list_snapshot(session)
    if not snap.items_by_exact_sku:
        return RequestSkuJevDecision(None, True, False, "no_price_snapshot")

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
    candidates = scored[:10]
    if not candidates:
        return RequestSkuJevDecision(None, True, False, "no_candidates")

    top_sku, top_score = candidates[0]
    second_score = candidates[1][1] if len(candidates) > 1 else 0.0
    margin = top_score - second_score
    threshold = float(settings.jev_bind_threshold)
    margin_min = float(settings.jev_bind_margin)
    shadow = settings.jev_shadow_mode
    auto = (
        not shadow
        and top_score >= threshold
        and margin >= margin_min
    )
    logger.debug(
        "request_sku_jev line={} top_sku={} score={} margin={} shadow={}",
        source_line[:80],
        top_sku,
        top_score,
        margin,
        shadow,
    )
    if auto:
        return RequestSkuJevDecision(top_sku, shadow, True, "auto_heuristic")
    return RequestSkuJevDecision(None, shadow, False, "manual_review")