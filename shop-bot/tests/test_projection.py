from decimal import Decimal

from app.services.projection import PriceRow, group_rows, product_key, rows_from_records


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


def test_same_color_storages_share_one_card() -> None:
    drafts = group_rows(
        [
            _row(generation="15", variant="", storage="256", sku_key="gb256", price=Decimal("70000.00")),
            _row(generation="15", variant="", storage="512", sku_key="gb512", price=Decimal("80000.00")),
            _row(generation="15", variant="", storage="256", color="White", sku_key="white", price=Decimal("71000.00")),
        ]
    )
    assert len(drafts) == 1
    card = drafts[0]
    assert card.title == "iPhone 15"
    assert card.price_min == Decimal("70000.00")
    assert [item.color for item in card.variants] == ["Black", "Black", "White"]
    assert [item.storage for item in card.variants] == ["256", "512", "256"]
    assert product_key("iphone", "15", "") == card.product_key


def test_variant_keeps_supplier_from_price_source() -> None:
    rows = rows_from_records(
        [
            {
                "brand": "Apple",
                "family": "iphone",
                "generation": "15",
                "variant": "",
                "storage": "256",
                "color": "Black",
                "region": "",
                "sim": "",
                "title": "raw",
                "price": "70000",
                "sku_key": "sku-black",
            }
        ],
        {"sku-black": (12, "BigOpt")},
    )
    draft = group_rows(rows)[0]
    stored = draft.variants[0].as_dict()
    assert stored["supplier_id"] == "12"
    assert stored["supplier_name"] == "BigOpt"
    assert stored["label"] == "256"


def test_empty_sku_gets_stable_variant_key() -> None:
    drafts = group_rows([_row(sku_key="", color="Blue"), _row(sku_key="", color="Blue", region="US")])
    assert len(drafts[0].sku_keys) == 2
    assert drafts[0].sku_keys[0] != drafts[0].sku_keys[1]
