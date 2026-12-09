"""Дерево каталога: уровни, лист, путь длиннее 64 байт."""

import zlib

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PriceListItem
from app.services.catalog_service import (
    CatalogRow,
    catalog_callback,
    classify_path,
    leaf_label,
    remember_catalog_tokens,
    resolve_catalog_token,
)
from app.telegram.keyboards import CallbackData
from decimal import Decimal


def _row(**kwargs: str) -> CatalogRow:
    base = dict(
        item_id=1,
        brand="Apple",
        family="iphone",
        generation="17",
        variant="Pro Max",
        storage="512GB",
        color="Orange",
        region="Japan",
        sim="",
        title="iPhone 17 Pro Max 512GB Orange Japan",
        price=Decimal("113700"),
        sku_key="sku",
    )
    base.update(kwargs)
    return CatalogRow(**base)  # type: ignore[arg-type]


def test_levels_then_country_leaf() -> None:
    rows = [
        _row(item_id=1, generation="17", variant="Pro Max", region="Japan"),
        _row(item_id=2, generation="17", variant="Pro", storage="256GB", color="Black", region="USA", sku_key="b"),
        _row(item_id=3, generation="16", variant="Pro", storage="128GB", color="Black", region="Japan", sku_key="c"),
    ]
    kind, level, options, _matched, consumed = classify_path(rows, "iphone")
    assert kind == "node" and level == "generation" and consumed == []
    assert [label for _key, label in options] == ["17", "16"]

    kind, level, options, _matched, consumed = classify_path(rows, "iphone~17")
    assert level == "variant"
    assert [label for _key, label in options] == ["Pro", "Pro Max"]

    kind, _level, _options, matched, consumed = classify_path(
        rows, "iphone~17~Pro Max~512GB~Orange"
    )
    assert kind == "leaf"
    assert consumed == ["17", "Pro Max", "512GB", "Orange"]
    assert len(matched) == 1
    assert leaf_label(matched[0]) == "Japan"


def test_callback_path_roundtrip_and_overflow() -> None:
    decoded = CallbackData.decode("emp:price_step:iphone~17~Pro Max:0")
    assert decoded is not None
    assert decoded.path == "iphone~17~Pro Max"
    assert decoded.arg == 0
    assert CallbackData(namespace="emp", action="menu_new").encode() == "emp:menu_new:0:0"

    path = "iphone~17~Pro Max~512GB~" + ("C" * 40)
    data, token = catalog_callback("emp", "price_step", path)
    assert token is not None
    assert "~" not in data.split(":")[2]
    assert len(data.encode("utf-8")) <= 64
    assert int(token) == (zlib.crc32(path.encode("utf-8")) & 0x7FFFFFFF or 1)


@pytest.mark.asyncio
async def test_overflow_token_resolves_from_dialog(
    db_session: AsyncSession,
) -> None:
    path = "iphone~17~Pro Max~512GB~" + ("C" * 40)
    _data, token = catalog_callback("emp", "req_step", path)
    assert token is not None
    await remember_catalog_tokens(
        db_session, 4242, {token: path}, mode="request", group_chat_id=-100
    )
    assert await resolve_catalog_token(db_session, 4242, int(token)) == path


def test_price_list_item_table_name() -> None:
    assert PriceListItem.__tablename__ == "price_list_items"
