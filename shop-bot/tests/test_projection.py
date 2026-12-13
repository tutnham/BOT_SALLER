from decimal import Decimal

from app.services.projection import PriceRow, group_rows, product_key


def _row(**overrides: str) -> PriceRow:
    data = {
        "brand": "Apple",
        "family": "iphone",
        "generation": "16",
        "variant": "Pro",
        "storage": "256",
        "color": "Black",
        "region": "EU",
        "sim": "eSIM",
        "title": "iPhone 16 Pro",
        "price": Decimal("100000.00"),
        "sku_key": "sku-black",
    }
    data.update(overrides)
    return PriceRow(**data)  # type: ignore[arg-type]


def test_colors_share_one_card_and_min_price() -> None:
    drafts = group_rows(
        [
            _row(),
            _row(color="White", sku_key="sku-white", price=Decimal("90000.50")),
            _row(family="ipad", generation="", variant="Air", storage="128", sku_key="pad", price=Decimal("50000")),
        ]
    )
    assert len(drafts) == 2
    iphone = next(item for item in drafts if item.family == "iphone")
    assert iphone.price_min == Decimal("90000.50")
    assert iphone.sku_keys == ("sku-black", "sku-white")
    assert iphone.title == "iPhone 16 Pro 256"
    assert product_key("iphone", "16", "Pro", "256") == iphone.product_key


def test_empty_sku_gets_stable_variant_key() -> None:
    drafts = group_rows([_row(sku_key="", color="Blue"), _row(sku_key="", color="Blue", region="US")])
    assert len(drafts[0].sku_keys) == 2
    assert drafts[0].sku_keys[0] != drafts[0].sku_keys[1]
