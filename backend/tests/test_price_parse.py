"""Unit tests for supplier price parsing (plan §11.1–6)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.parsers.price_parse import (
    count_price_like_tokens,
    parse_price_from_text,
    regex_fallback_line_items,
)
from app.parsers.regex_parser import parse_supplier_reply


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("127.5к", Decimal("127500")),
        ("127,5к", Decimal("127500")),
        ("127.5k", Decimal("127500")),
        ("90к", Decimal("90000")),
        ("127500", Decimal("127500")),
        ("127 500", Decimal("127500")),
    ],
)
def test_decimal_thousands_and_full_integer(text: str, expected: Decimal) -> None:
    result = parse_price_from_text(text)
    assert result.price == expected
    assert result.price != Decimal("5000")


def test_product_line_implicit_98() -> None:
    result = parse_price_from_text("17 pro 256 blue eSIM 98")
    assert result.price == Decimal("98000")


def test_product_line_implicit_93_1() -> None:
    result = parse_price_from_text("17 pro 256 blue eSIM 93.1")
    assert result.price == Decimal("93100")


def test_product_line_implicit_119_5() -> None:
    result = parse_price_from_text("18 Pro Max 256GB Glacier Esim 119.5")
    assert result.price == Decimal("119500")


def test_standalone_98_not_price() -> None:
    result = parse_price_from_text("98")
    assert result.price is None


def test_storage_256gb_not_price() -> None:
    result = parse_price_from_text("256GB")
    assert result.price is None


def test_model_18_not_price() -> None:
    result = parse_price_from_text("18 Pro Max")
    assert result.price is None


def test_full_line_with_suffix_k_via_reply_parser() -> None:
    parsed = parse_supplier_reply("18 Pro Max 256GB Glacier Esim 127.5к")
    assert parsed.price == Decimal("127500")


def test_count_price_like_tokens_counts_distinct_prices() -> None:
    text = (
        "iPhone 15 256GB Black 70000\n"
        "17 pro 256 blue eSIM 98\n"
        "iPhone 14 Pro 127500 руб\n"
        "iPhone 15 256GB Black 70000"
    )
    assert count_price_like_tokens(text) == 3


def test_count_price_like_tokens_ignores_storage_and_noise() -> None:
    assert count_price_like_tokens("256GB") == 0
    assert count_price_like_tokens("17 Pro Max") == 0
    assert count_price_like_tokens("привет как дела") == 0
    assert count_price_like_tokens("") == 0


def test_regex_fallback_parses_implicit_channel_line() -> None:
    items = regex_fallback_line_items("iPhone 17 Pro 256 blue eSIM 98")
    assert len(items) == 1
    item = items[0]
    assert "17 Pro" in item.model
    assert item.storage == "256GB"
    assert item.color == "Blue"
    assert item.price == Decimal("98000")
    assert item.currency == "RUB"
    assert 0.0 < item.confidence <= 1.0


def test_regex_fallback_parses_explicit_channel_line() -> None:
    items = regex_fallback_line_items("iPhone 15 256GB Black 70000")
    assert len(items) == 1
    assert items[0].price == Decimal("70000")
    assert items[0].storage == "256GB"
    assert items[0].color == "Black"


def test_regex_fallback_skips_non_iphone_and_priceless_lines() -> None:
    text = (
        "Samsung S25 Ultra 127500 руб\n"
        "просто текст без цен\n"
        "iPhone 15 256GB Black 70000"
    )
    items = regex_fallback_line_items(text)
    assert [item.price for item in items] == [Decimal("70000")]


def test_regex_fallback_multi_line_post() -> None:
    text = (
        "iPhone 15 256GB Black 70000\n"
        "iPhone 15 Pro 256GB Black 85000\n"
        "18 Pro Max 256GB Glacier Esim 119.5"
    )
    items = regex_fallback_line_items(text)
    assert [item.price for item in items] == [
        Decimal("70000"),
        Decimal("85000"),
        Decimal("119500"),
    ]


def test_sim_for_materialized_line_unique_price_row() -> None:
    from app.parsers.price_parse import sim_for_materialized_line

    text = (
        "18 Pro 256GB Burgundy 1Sim+Esim 117000\n"
        "18 Pro 256GB Burgundy Esim 108500"
    )
    price_combo = Decimal("117000")
    assert (
        sim_for_materialized_line(text, price_combo, "eSIM")
        == "1 SIM + eSIM"
    )
    assert sim_for_materialized_line(text, Decimal("108500"), None) == "eSIM"


def test_sim_for_materialized_line_ambiguous_price_keeps_fallback() -> None:
    from app.parsers.price_parse import sim_for_materialized_line

    text = "18 Pro 256GB 117000\n17 Pro 256GB 117000"
    assert sim_for_materialized_line(text, Decimal("117000"), "eSIM") == "eSIM"
