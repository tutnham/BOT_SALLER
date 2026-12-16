"""Natural-language synonyms for /deal and cheaper-price phrases (TECH DOC §11)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

_REQUEST_ID_RE = re.compile(r"#(\d+)")
# Digits not part of a #request_id token (avoid treating #12 as a price).
_PRICE_RE = re.compile(
    r"(?<![#\d])(\d[\d\s]*(?:[.,]\d+)?)\s*(?:₽|руб(?:\.|лей)?)?",
    re.IGNORECASE,
)
_SUPPLIER_ID_RE = re.compile(
    r"(?:поставщик(?:а|у|ом)?|supplier)\s*#?(\d+)",
    re.IGNORECASE,
)
_DEAL_PRICE_RE = re.compile(
    r"(?:за|по\s+цене|цена)\s*(\d[\d\s]*(?:[.,]\d+)?)\s*(?:₽|руб(?:\.|лей)?)?",
    re.IGNORECASE,
)

_CHEAPER_PATTERNS = (
    re.compile(r"^дешевле\b", re.IGNORECASE),
    re.compile(r"\bнайди\s+дешевле\b", re.IGNORECASE),
    re.compile(r"\bсделай\s+дешевле\b", re.IGNORECASE),
)

_DEAL_PATTERNS = (
    re.compile(r"\bберу\b", re.IGNORECASE),
    re.compile(r"\bбер[её]м\b", re.IGNORECASE),
    re.compile(r"закрыва(?:ем|й)\s+сделку", re.IGNORECASE),
)


@dataclass(frozen=True)
class NLCommand:
    intent: Literal["deal", "cheaper"]
    request_id: int | None
    supplier_id: int | None = None
    price: Decimal | None = None


def _extract_request_id(text: str, reply_text: str | None) -> int | None:
    for candidate in (text, reply_text or ""):
        match = _REQUEST_ID_RE.search(candidate)
        if match:
            return int(match.group(1))
    return None


def _parse_price_token(raw: str) -> Decimal | None:
    cleaned = raw.replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _extract_deal_price(text: str) -> Decimal | None:
    match = _DEAL_PRICE_RE.search(text)
    if match:
        return _parse_price_token(match.group(1))
    matches = list(_PRICE_RE.finditer(text))
    if not matches:
        return None
    return _parse_price_token(matches[-1].group(1))


def _extract_supplier_id(text: str) -> int | None:
    match = _SUPPLIER_ID_RE.search(text)
    if not match:
        return None
    return int(match.group(1))


def parse_nl_command(
    text: str,
    *,
    reply_text: str | None = None,
) -> NLCommand | None:
    """
    Map free-text employee phrases to deal/cheaper intents.

    Returns None when no synonym matches.
    """
    stripped = text.strip()
    if not stripped or stripped.startswith("/"):
        return None

    request_id = _extract_request_id(stripped, reply_text)

    for pattern in _CHEAPER_PATTERNS:
        if pattern.search(stripped):
            return NLCommand(intent="cheaper", request_id=request_id)

    for pattern in _DEAL_PATTERNS:
        if pattern.search(stripped):
            return NLCommand(
                intent="deal",
                request_id=request_id,
                supplier_id=_extract_supplier_id(stripped),
                price=_extract_deal_price(stripped),
            )

    return None