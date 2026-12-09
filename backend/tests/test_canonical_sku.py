from app.parsers.canonical_sku import (
    build_canonical_sku_key,
    parse_batch_line,
    request_covers_price_key,
)


def test_iphone_14_yellow_key() -> None:
    attrs = parse_batch_line("14 128GB Yellow")
    key = build_canonical_sku_key(attrs)
    assert key == "v1|apple|iphone|14|128|yellow|*|*"


def test_17_air_black_key() -> None:
    attrs = parse_batch_line("17 Air 256GB Black")
    key = build_canonical_sku_key(attrs)
    assert key == "v1|apple|iphone|17-air|256|black|*|*"


def test_16_variants_differ() -> None:
    keys = {
        build_canonical_sku_key(parse_batch_line(line))
        for line in ("16 512GB Pink", "16e 128GB Black", "16 Plus 128GB Black", "16 Pro Max 256GB Desert")
    }
    assert len(keys) == 4


def test_storage_1tb_key_uses_1024() -> None:
    attrs = parse_batch_line("15 Pro 1TB Natural")
    key = build_canonical_sku_key(attrs)
    assert key is not None
    assert "|1024|" in key


def test_storage_variants_normalize() -> None:
    keys = [
        build_canonical_sku_key(parse_batch_line(line))
        for line in (
            "14 128GB Yellow",
            "14 256GB Yellow",
            "14 512GB Midnight",
            "15 Pro 1TB Natural",
        )
    ]
    storages = {key.split("|")[4] for key in keys if key}
    assert storages == {"128", "256", "512", "1024"}


def test_explicit_iphone_prefix_builds_key() -> None:
    key = build_canonical_sku_key(parse_batch_line("iPhone 15 256GB Black"))
    assert key == "v1|apple|iphone|15|256|black|*|*"
    cyr = build_canonical_sku_key(parse_batch_line("айфон 17 про 256GB"))
    assert cyr == "v1|apple|iphone|17-pro|256|*|*|*"


def test_request_without_color_covers_priced_color() -> None:
    request_key = build_canonical_sku_key(parse_batch_line("iphone 17 pro 512"))
    priced = build_canonical_sku_key(parse_batch_line("iphone 17 pro 512 black"))
    other_color = build_canonical_sku_key(parse_batch_line("iphone 17 pro 512 white"))
    other_storage = build_canonical_sku_key(parse_batch_line("iphone 17 pro 256 black"))
    assert request_key is not None and priced is not None
    assert other_color is not None and other_storage is not None
    assert request_covers_price_key(request_key, priced)
    assert request_covers_price_key(priced, priced)
    assert not request_covers_price_key(other_color, priced)
    assert not request_covers_price_key(request_key, other_storage)


def test_bare_storage_without_unit_matches_gb() -> None:
    bare = build_canonical_sku_key(parse_batch_line("iphone 17 pro 512"))
    with_unit = build_canonical_sku_key(parse_batch_line("iphone 17 pro 512GB"))
    colored = build_canonical_sku_key(parse_batch_line("iphone 17 pro 512 black"))
    assert bare == "v1|apple|iphone|17-pro|512|*|*|*"
    assert bare == with_unit
    assert colored == "v1|apple|iphone|17-pro|512|black|*|*"


def test_non_iphone_line_has_no_canonical_key() -> None:
    assert build_canonical_sku_key(parse_batch_line("25 ultra 512 black")) is None
    assert build_canonical_sku_key(parse_batch_line("13 air 256")) is None


def test_empty_lines_ignored_by_splitter() -> None:
    from app.parsers.batch_lines import split_batch_source_text

    lines = split_batch_source_text("14 128GB Yellow\n\n14 256GB Yellow\n")
    assert [item.source_text for item in lines] == ["14 128GB Yellow", "14 256GB Yellow"]


def test_duplicates_kept() -> None:
    from app.parsers.batch_lines import split_batch_source_text

    lines = split_batch_source_text("14 128GB Yellow\n14 128GB Yellow")
    assert len(lines) == 2
