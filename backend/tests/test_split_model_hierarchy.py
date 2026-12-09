"""Иерархия названия: бренд, семейство, поколение, вариант."""

from app.parsers.product_normalizer import fields_from_title, split_model_hierarchy


def test_iphone_pro_max() -> None:
    hier = split_model_hierarchy("iPhone 17 Pro Max")
    assert hier.brand == "Apple"
    assert hier.family == "iphone"
    assert hier.generation == "17"
    assert hier.variant == "Pro Max"


def test_macbook_air() -> None:
    hier = split_model_hierarchy("MacBook Air 13 M4")
    assert hier.brand == "Apple"
    assert hier.family == "macbook"
    assert hier.generation == "13"
    assert hier.variant == "Air"


def test_samsung_ultra() -> None:
    hier = split_model_hierarchy("Samsung Galaxy S25 Ultra")
    assert hier.brand == "Samsung"
    assert hier.family == "samsung"
    assert hier.generation == "S25"
    assert hier.variant == "Ultra"


def test_empty_and_garbage() -> None:
    assert split_model_hierarchy("") == split_model_hierarchy(None)
    assert split_model_hierarchy("???").family is None
    assert split_model_hierarchy("аккумулятор").generation is None


def test_fields_keep_color_storage_and_country() -> None:
    fields = fields_from_title("iPhone 17 Pro Max 512GB Orange Japan")
    assert fields["generation"] == "17"
    assert fields["variant"] == "Pro Max"
    assert fields["storage"] == "512GB"
    assert fields["color"] == "Orange"
    assert fields["region"] == "Japan"
