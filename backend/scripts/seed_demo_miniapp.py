"""Демо-данные для показ-стенда мини-аппа: экраны заполнены без живого Telegram.

Идемпотентен: каждая строка занимает зарезервированный диапазон id, повторный
запуск обновляет те же строки, а не множит новые. ``--reset`` вычищает их перед
наполнением. ``scripts/seed_demo.py`` не трогаем — он сеет whitelist-словари для
основного контура и читается по-другому.

Запуск только на показ-стенде: ``MINIAPP_DEMO_SEED=1 uv run python -m scripts.seed_demo_miniapp [--reset]``.
Без этой переменной скрипт выходит и базу не открывает. На боевой базе не запускать.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db.models import (
    BusinessConnection,
    ClientGroup,
    ClientGroupAssignment,
    ClientGroupMessage,
    ClientGroupRead,
    Deal,
    DealOutcome,
    Employee,
    MarkupRule,
    MessageIn,
    Owner,
    PendingChat,
    PriceListDraft,
    PricePublishChannel,
    Quote,
    QuoteSource,
    Request,
    RequestBatch,
    RequestPriceSelection,
    RequestStatus,
    Supplier,
    SupplierChatType,
    SupplierMessageItem,
    TelegramOutbox,
    WebhookInbox,
)
from app.services.markup_service import seed_markup_rule_rows

# Зарезервированные диапазоны: свои id означают, что сид не конфликтует с боевыми
# заявками и что повторный запуск обновляет ровно те же строки.
E_EMP = 900_000
E_SUP = 910_000
E_GROUP = 920_000
E_BATCH = 930_000
E_REQ = 940_000
E_QUOTE = 950_000
E_SEL = 960_000
E_DEAL = 970_000
E_DRAFT = 980_000
E_PUB = 985_000
E_CMSG = 990_000
E_OUT = 992_000
E_IN = 993_000
E_BIZ = 995_000
E_MIN = 996_000
E_ITEM = 997_000

TG_STAFF = (9_000_000_011, 9_000_000_012, 9_000_000_013)
TG_SUPPLIER = (9_000_000_021, 9_000_000_022, 9_000_000_023, 9_000_000_024)
TG_BOT_USER = (9_000_000_031, 9_000_000_032)
TG_CLIENTS = (9_000_000_051, 9_000_000_052, 9_000_000_061)
TG_PENDING = (9_000_000_041, 9_000_000_042)
CHAT_GROUPS = (-1_009_000_000_001, -1_009_000_000_002, -1_009_000_000_003)
CHAT_PENDING = (-1_009_000_000_101, -1_009_000_000_102)
CHAT_PUBLISH = -1_009_000_000_201
DEMO_CHAT_IDS = CHAT_GROUPS + CHAT_PENDING + (CHAT_PUBLISH,)


def _env_int(*names: str) -> int | None:
    for name in names:
        raw = os.environ.get(name, "").strip()
        if raw:
            return int(raw)
    return None


def _now() -> datetime:
    return datetime.now(UTC)


def _ago(**kwargs: int) -> datetime:
    return _now() - timedelta(**kwargs)


def _d(value: str | None) -> Decimal | None:
    """Деньги в скрипте написаны через пробел для читаемости — убираем разделитель."""
    if value is None:
        return None
    return Decimal(value.replace(" ", "").replace("₽", ""))


async def _upsert(session: AsyncSession, model: type, rows: list[dict[str, object]], keys: list[str]) -> None:
    """Конфликт по естественному ключу = обновление, а не вторая taka строки."""
    for row in rows:
        changed = {k: v for k, v in row.items() if k not in keys}
        stmt = insert(model).values(**row)
        await session.execute(stmt.on_conflict_do_update(index_elements=keys, set_=changed))


async def _resync_sequence(session: AsyncSession, table: str) -> None:
    await session.execute(
        text(
            f"SELECT setval(pg_get_serial_sequence('{table}','id'), "
            f"(SELECT COALESCE(MAX(id),0)+1 FROM {table}), false)"
        )
    )


# ------------------------------------------------------------------ словари


async def _seed_people(session: AsyncSession) -> dict[str, int]:
    owner_tg = _env_int("DEMO_OWNER_TG_ID", "SEED_OWNER_TELEGRAM_ID")
    staff_tg = _env_int("DEMO_EMPLOYEE_TG_ID", "SEED_EMPLOYEE_TELEGRAM_ID")
    names = ["Анна Ковалёва", "Игорь Титов", "Пётр Смирнов"]
    employees = [
        {
            "id": E_EMP + i,
            "telegram_id": tg,
            "name": name,
            "active": i <= 2,
            "created_at": _ago(days=40 - i),
        }
        for i, (tg, name) in enumerate(zip(TG_STAFF, names, strict=False), start=1)
    ]
    if staff_tg is not None:
        employees.append(
            {
                "id": E_EMP + 9,
                "telegram_id": staff_tg,
                "name": "Менеджер стенда",
                "active": True,
                "created_at": _ago(days=12),
            }
        )
    await _upsert(session, Employee, employees, ["id"])

    owners: list[dict[str, object]] = [
        {"telegram_id": TG_STAFF[0], "name": "Владелец стенда"},
    ]
    if owner_tg is not None:
        owners.append({"telegram_id": owner_tg, "name": "Владелец"})
    for row in owners:
        stmt = insert(Owner).values(**row, dm_ok=False, created_at=_ago(days=60))
        await session.execute(stmt.on_conflict_do_update(index_elements=["telegram_id"], set_={"name": row["name"]}))

    suppliers = [
        {
            "id": E_SUP + 1,
            "telegram_id": TG_SUPPLIER[0],
            "name": "Техно-Опт",
            "active": True,
            "rfq_enabled": True,
            "dm_ok": True,
            "price_channel_id": -1_002_003_004_001,
            "price_channel_username": "tehno_opt_price",
            "last_price_sync_at": _ago(hours=7),
            "created_at": _ago(days=90),
        },
        {
            "id": E_SUP + 2,
            "telegram_id": TG_SUPPLIER[1],
            "name": "Mobile Distribution",
            "active": True,
            "rfq_enabled": True,
            "dm_ok": True,
            "price_channel_id": -1_002_003_004_002,
            "price_channel_username": "md_price",
            "last_price_sync_at": _ago(hours=9),
            "created_at": _ago(days=75),
        },
        {
            "id": E_SUP + 3,
            "telegram_id": TG_SUPPLIER[2],
            "name": "Power Station Warehouse",
            "active": True,
            "rfq_enabled": False,
            "dm_ok": False,
            "price_channel_id": None,
            "price_channel_username": None,
            "last_price_sync_at": _ago(days=3),
            "created_at": _ago(days=30),
        },
        {
            "id": E_SUP + 4,
            "telegram_id": TG_SUPPLIER[3],
            "name": "Склад «Запас»",
            "active": False,
            "rfq_enabled": False,
            "dm_ok": False,
            "price_channel_id": None,
            "price_channel_username": None,
            "bot_source_key": "bot:9000000024",
            "bot_peer_id": TG_SUPPLIER[3],
            "bot_enabled": True,
            "bot_last_sync_at": _ago(hours=20),
            "bot_last_collect_at": _ago(hours=20),
            "created_at": _ago(days=14),
        },
    ]
    await _upsert(session, Supplier, suppliers, ["id"])

    groups = [
        {"id": E_GROUP + 1, "chat_id": CHAT_GROUPS[0], "title": "ООО «Ромб» — закупки", "active": True},
        {"id": E_GROUP + 2, "chat_id": CHAT_GROUPS[1], "title": "Стройтехника, база", "active": True},
        {"id": E_GROUP + 3, "chat_id": CHAT_GROUPS[2], "title": "Маркет «Оптима» (архив)", "active": False},
    ]
    await _upsert(session, ClientGroup, groups, ["chat_id"])

    assignments = [
        {"employee_id": E_EMP + 1, "client_group_id": E_GROUP + 1, "created_at": _ago(days=20)},
        {"employee_id": E_EMP + 1, "client_group_id": E_GROUP + 2, "created_at": _ago(days=20)},
        {"employee_id": E_EMP + 2, "client_group_id": E_GROUP + 1, "created_at": _ago(days=9)},
    ]
    if staff_tg is not None:
        assignments.extend(
            {
                "employee_id": E_EMP + 9,
                "client_group_id": group_id,
                "created_at": _ago(days=5),
            }
            for group_id in (E_GROUP + 1, E_GROUP + 2)
        )
    await _upsert(session, ClientGroupAssignment, assignments, ["employee_id", "client_group_id"])

    pending = [
        {
            "chat_id": CHAT_PENDING[0],
            "chat_type": SupplierChatType.private,
            "title": "Сергей — техника",
            "invited_by_tg_id": TG_STAFF[0],
            "created_at": _ago(hours=5),
        },
        {
            "chat_id": CHAT_PENDING[1],
            "chat_type": SupplierChatType.supergroup,
            "title": "Закупки | ГК «Вертикаль»",
            "invited_by_tg_id": TG_STAFF[1],
            "created_at": _ago(days=1, hours=3),
        },
        {
            "chat_id": TG_PENDING[0],
            "chat_type": SupplierChatType.business_dm,
            "title": "Марина (личный чат)",
            "invited_by_tg_id": TG_STAFF[0],
            "created_at": _ago(days=2),
        },
    ]
    await _upsert(session, PendingChat, pending, ["chat_id"])

    publish = [
        {
            "id": E_PUB + 1,
            "chat_id": CHAT_PUBLISH,
            "title": "Прайс для клиентов",
            "source": "manual",
            "active": True,
            "created_by_telegram_id": TG_STAFF[0],
            "created_at": _ago(days=25),
            "updated_at": _ago(days=25),
        }
    ]
    await _upsert(session, PricePublishChannel, publish, ["chat_id"])

    business = [
        {
            "id": E_BIZ + 1,
            "tg_user_id": TG_BOT_USER[0],
            "business_connection_id": "bc_demo_0001",
            "can_reply": True,
            "can_read_messages": True,
            "is_enabled": True,
            "raw_rights": {"messages": {"can_send": True}},
            "created_at": _ago(days=18),
            "updated_at": _ago(days=1),
        },
        {
            "id": E_BIZ + 2,
            "tg_user_id": TG_BOT_USER[1],
            "business_connection_id": "bc_demo_0002",
            "can_reply": False,
            "can_read_messages": True,
            "is_enabled": True,
            "raw_rights": {"messages": {"can_send": False}},
            "created_at": _ago(days=4),
            "updated_at": _ago(days=4),
        },
    ]
    await _upsert(session, BusinessConnection, business, ["tg_user_id"])

    rules = await session.execute(select(MarkupRule.id).limit(1))
    if rules.scalar_one_or_none() is None:
        session.add_all(seed_markup_rule_rows())

    return {
        # Владелец — TG_STAFF[0], сотрудник стенда — TG_STAFF[1]: иначе метки прочтения
        # двух ролей сливаются в одну строку и бейдж «не прочитано» исчезает.
        "owner_tg": owner_tg if owner_tg is not None else TG_STAFF[0],
        "staff_id": E_EMP + 9 if staff_tg is not None else E_EMP + 2,
        "staff_tg": staff_tg if staff_tg is not None else TG_STAFF[1],
    }


# -------------------------------------------------------------------- заявки

LINES = [
    ("iPhone 16 Pro 256 ГБ, титановый — 3 шт", "iphone|16-pro|256|titanium|*", "iphone-16-pro-256-titanium", 3),
    ("iPhone 15 128 ГБ, чёрный — 5 шт", "iphone|15|128|black|*", "iphone-15-128-black", 5),
    ("MacBook Air 13 M3 512 ГБ, полночный синий — 2 шт", "macbook-air|13-m3|512|midnight|*", "macbook-air-13-m3-512-midnight", 2),
    ("iPad 10 64 ГБ Wi-Fi — 4 шт", "ipad|10|64|space-grey|*", "ipad-10-64-space-grey", 4),
    ("Jackery Explorer 300 — 1 шт", "jackery|explorer-300|*|*|*", "jackery-explorer-300", 1),
    ("Apple Watch Series 10 46 мм — 2 шт", "watch|s10|46|midnight|*", "apple-watch-series-10-46-midnight", 2),
    ("Samsung Galaxy S24 Ultra 512 ГБ — 2 шт", "galaxy-s24-ultra|512|titanium|*", "samsung-galaxy-s24-ultra-512", 2),
    ("AirPods Pro 2 USB-C — 6 шт", "airpods-pro|2|usb-c|*|*", "airpods-pro-2-usb-c", 6),
    ("Блок питания 96 Вт USB-C — 10 шт", "charger|96w|usb-c|*|*", "charger-96w-usb-c", 10),
    ("iPhone 17 Pro Max 512 ГБ — 1 шт", "iphone|17-pro-max|512|desert|*", "iphone-17-pro-max-512-desert", 1),
    ("Mac mini M4 16/256 — 2 шт", "mac-mini|m4|256|silver|*", "mac-mini-m4-256-silver", 2),
    ("Компрессор 12 В автомобильный — 3 шт", "compressor|12v|auto|*|*", "compressor-12v-auto", 3),
]

STATUS_PLAN = [
    (RequestStatus.priced, "published"),
    (RequestStatus.awaiting_answers, "collecting"),
    (RequestStatus.open, "unknown"),
    (RequestStatus.bargaining, "provisional"),
    (RequestStatus.priced, "finalized"),
    (RequestStatus.needs_recheck, "known_today"),
    (RequestStatus.closed, "published"),
    (RequestStatus.cancelled, "unresolved"),
    (RequestStatus.awaiting_answers, "collecting"),
    (RequestStatus.open, "unknown"),
    (RequestStatus.priced, "published"),
    (RequestStatus.closed, "published"),
]

BRANDS = {"iphone": "apple", "macbook": "apple", "ipad": "apple", "watch": "apple", "airpods": "apple", "mac": "apple"}


async def _seed_requests(session: AsyncSession, people: dict[str, int]) -> None:
    """Заявки всех рабочих статусов: чётные — «мои», нечётные — чужие для scope=all."""
    rows = []
    for i, (source_text, sku, slug, qty) in enumerate(LINES, start=1):
        status, price_state = STATUS_PLAN[i - 1]
        created = _ago(days=6 - (i // 2), hours=i % 5)
        brand = next((v for k, v in BRANDS.items() if k in slug), "other")
        rows.append(
            {
                "id": E_REQ + i,
                "group_chat_id": CHAT_GROUPS[0] if i % 3 else CHAT_GROUPS[1],
                "employee_id": people["staff_id"] if i % 2 else E_EMP + 1,
                "source_line": source_text,
                "canonical_sku_key": sku,
                "normalizer_version": "v1",
                "normalization_confidence": round(0.62 + (i % 4) * 0.09, 2),
                "requested_qty": qty,
                "price_state": price_state,
                "source_text": source_text,
                "normalized_json": {"sku_key": slug, "qty": qty, "brand": brand},
                "status": status,
                "recheck_at": _ago(hours=2) if status is RequestStatus.needs_recheck else None,
                "created_at": created,
                "updated_at": created + timedelta(minutes=12 * i),
            }
        )
    await _upsert(session, Request, rows, ["id"])


async def _seed_batches(session: AsyncSession, people: dict[str, int]) -> None:
    staff_id = people["staff_id"]
    batches = [
        {
            "id": E_BATCH + 1,
            "group_chat_id": CHAT_GROUPS[1],
            "employee_id": staff_id,
            "source_text": (
                "1) iPhone 16 Pro 256 ГБ, титановый — 3 шт\n"
                "2) AirPods Pro 2 USB-C — 6 шт\n"
                "3) Блок питания 96 Вт USB-C — 10 шт"
            ),
            "status": "awaiting_confirmation",
            "items_total": 3,
            "items_priced": 1,
            "items_unresolved": 1,
            "version": 3,
            "created_at": _ago(hours=4),
            "updated_at": _ago(minutes=35),
            "selection_version": 0,
        },
        {
            "id": E_BATCH + 2,
            "group_chat_id": CHAT_GROUPS[0],
            "employee_id": E_EMP + 2,
            "source_text": "1) iPad 10 64 ГБ Wi-Fi — 4 шт\n2) Mac mini M4 16/256 — 2 шт",
            "status": "published",
            "items_total": 2,
            "items_priced": 2,
            "items_unresolved": 0,
            "version": 5,
            "created_at": _ago(days=2),
            "updated_at": _ago(days=2, hours=-3),
            "finalized_at": _ago(days=2, hours=1),
            "published_at": _ago(days=2, hours=1),
            "selection_version": 2,
        },
    ]
    await _upsert(session, RequestBatch, batches, ["id"])

    linked = [
        {
            "id": E_REQ + 901,
            "batch_id": E_BATCH + 1,
            "line_no": 1,
            "group_chat_id": CHAT_GROUPS[1],
            "employee_id": staff_id,
            "source_text": "iPhone 16 Pro 256 ГБ, титановый — 3 шт",
            "source_line": "iPhone 16 Pro 256 ГБ, титановый — 3 шт",
            "canonical_sku_key": "iphone|16-pro|256|titanium|*",
            "requested_qty": 3,
            "price_state": "published",
            "status": RequestStatus.priced,
            "created_at": _ago(hours=4),
            "updated_at": _ago(minutes=35),
        },
        {
            "id": E_REQ + 902,
            "batch_id": E_BATCH + 1,
            "line_no": 2,
            "group_chat_id": CHAT_GROUPS[1],
            "employee_id": staff_id,
            "source_text": "AirPods Pro 2 USB-C — 6 шт",
            "source_line": "AirPods Pro 2 USB-C — 6 шт",
            "canonical_sku_key": "airpods-pro|2|usb-c|*|*",
            "requested_qty": 6,
            "price_state": "collecting",
            "status": RequestStatus.awaiting_answers,
            "created_at": _ago(hours=4),
            "updated_at": _ago(minutes=35),
        },
        {
            "id": E_REQ + 903,
            "batch_id": E_BATCH + 1,
            "line_no": 3,
            "group_chat_id": CHAT_GROUPS[1],
            "employee_id": staff_id,
            "source_text": "Блок питания 96 Вт USB-C — 10 шт",
            "source_line": "Блок питания 96 Вт USB-C — 10 шт",
            "canonical_sku_key": "charger|96w|usb-c|*|*",
            "requested_qty": 10,
            "price_state": "unresolved",
            "status": RequestStatus.open,
            "created_at": _ago(hours=4),
            "updated_at": _ago(minutes=35),
        },
        {
            "id": E_REQ + 904,
            "batch_id": E_BATCH + 2,
            "line_no": 1,
            "group_chat_id": CHAT_GROUPS[0],
            "employee_id": E_EMP + 2,
            "source_text": "iPad 10 64 ГБ Wi-Fi — 4 шт",
            "source_line": "iPad 10 64 ГБ Wi-Fi — 4 шт",
            "canonical_sku_key": "ipad|10|64|space-grey|*",
            "requested_qty": 4,
            "price_state": "published",
            "status": RequestStatus.priced,
            "created_at": _ago(days=2),
            "updated_at": _ago(days=2, hours=-3),
        },
        {
            "id": E_REQ + 905,
            "batch_id": E_BATCH + 2,
            "line_no": 2,
            "group_chat_id": CHAT_GROUPS[0],
            "employee_id": E_EMP + 2,
            "source_text": "Mac mini M4 16/256 — 2 шт",
            "source_line": "Mac mini M4 16/256 — 2 шт",
            "canonical_sku_key": "mac-mini|m4|256|silver|*",
            "requested_qty": 2,
            "price_state": "finalized",
            "status": RequestStatus.closed,
            "created_at": _ago(days=2),
            "updated_at": _ago(days=2, hours=-3),
        },
    ]
    await _upsert(session, Request, linked, ["id"])


QUOTES = [
    # (request offset, supplier id, initial, bargain, final, qty, source, confidence)
    (1, E_SUP + 1, "108 400.00", None, "114 900.00", 3, QuoteSource.llm, 0.91),
    (1, E_SUP + 2, "110 000.00", "106 500.00", "112 700.00", 3, QuoteSource.regex, 0.64),
    (1, E_SUP + 3, "112 300.00", None, "119 100.00", 3, QuoteSource.manual, None),
    (2, E_SUP + 1, "62 900.00", None, "66 900.00", 5, QuoteSource.llm, 0.88),
    (2, E_SUP + 2, "61 400.00", None, "65 400.00", 5, QuoteSource.operator_corrected, 0.72),
    (4, E_SUP + 2, "47 800.00", None, "51 200.00", 4, QuoteSource.llm, 0.83),
    (5, E_SUP + 3, "24 600.00", None, "27 100.00", 1, QuoteSource.regex, 0.55),
    (6, E_SUP + 1, "39 500.00", None, "42 900.00", 2, QuoteSource.llm, 0.9),
    (7, E_SUP + 2, "89 200.00", "86 000.00", "93 400.00", 2, QuoteSource.llm, 0.79),
    (8, E_SUP + 1, "19 400.00", None, "21 300.00", 6, QuoteSource.manual, None),
    (11, E_SUP + 2, "131 500.00", None, "139 900.00", 1, QuoteSource.llm, 0.94),
    (12, E_SUP + 1, "114 000.00", None, "121 400.00", 2, QuoteSource.llm, 0.86),
    (901, E_SUP + 1, "107 900.00", None, "114 300.00", 3, QuoteSource.llm, 0.87),
    (904, E_SUP + 2, "33 900.00", None, "36 400.00", 4, QuoteSource.regex, 0.68),
    (905, E_SUP + 1, "63 500.00", None, "67 800.00", 2, QuoteSource.llm, 0.92),
]

PUBLISHED = [
    # (request offset, supplier id, purchase, client, qty, version, reason)
    (1, E_SUP + 1, "108 400.00", "114 900.00", 3, 2, "channel_min"),
    (2, E_SUP + 2, "61 400.00", "65 400.00", 5, 1, "channel_min"),
    (5, E_SUP + 3, "24 600.00", "27 100.00", 1, 1, "manual_override"),
    (11, E_SUP + 2, "131 500.00", "139 900.00", 1, 3, "parser_max"),
    (12, E_SUP + 1, "114 000.00", "121 400.00", 2, 1, "channel_min"),
    (901, E_SUP + 1, "107 900.00", "114 300.00", 3, 1, "channel_min"),
    (904, E_SUP + 2, "33 900.00", "36 400.00", 4, 1, "channel_min"),
]


async def _seed_prices(session: AsyncSession, people: dict[str, int]) -> None:
    staff_id = people["staff_id"]
    sku_by_offset = {i: line[2] for i, line in enumerate(LINES, start=1)}
    quote_rows = []
    for n, (offset, supplier_id, initial, bargain, final, qty, source, conf) in enumerate(QUOTES, start=1):
        created = _ago(days=5, hours=n)
        purchase = _d(bargain or initial)
        quote_rows.append(
            {
                "id": E_QUOTE + n,
                "request_id": E_REQ + offset,
                "supplier_id": supplier_id,
                "price_initial": _d(initial),
                "price_bargain": _d(bargain),
                "qty": qty,
                "available": True,
                "condition": "новая" if n % 4 else "витринная",
                "source": source,
                "confidence": conf,
                "markup_rub": _d(final) - purchase,
                "price_final": _d(final),
                "created_at": created,
                "observed_at": created,
                "updated_at": created,
            }
        )
    await _upsert(session, Quote, quote_rows, ["id"])

    sel_rows = []
    for n, (offset, supplier_id, purchase, client, qty, version, reason) in enumerate(PUBLISHED, start=1):
        sel_rows.append(
            {
                "id": E_SEL + n,
                "request_id": E_REQ + offset,
                "canonical_sku_key": sku_by_offset.get(offset),
                "status": "published",
                "selected_supplier_id": supplier_id,
                "purchase_unit_price": _d(purchase),
                "requested_qty": qty,
                "client_unit_price": _d(client),
                "selection_reason": reason,
                "candidate_count": 3 if offset in (1, 2) else 1,
                "selection_version": version,
                "selected_at": _ago(hours=6 * n),
                "idempotency_key": f"demo:selection:{n}",
                "published_at": _ago(hours=6 * n),
                "published_by": staff_id,
                "publication_reason": "first_price_publication",
            }
        )
    sel_rows.append(
        {
            "id": E_SEL + 90,
            "request_id": E_REQ + 7,
            "canonical_sku_key": sku_by_offset.get(7),
            "status": "provisional",
            "selected_supplier_id": E_SUP + 2,
            "purchase_unit_price": _d("89 200.00"),
            "requested_qty": 2,
            "client_unit_price": _d("93 400.00"),
            "selection_reason": "collecting",
            "candidate_count": 2,
            "selection_version": 1,
            "selected_at": _ago(minutes=40),
            "idempotency_key": "demo:selection:provisional",
        }
    )
    await _upsert(session, RequestPriceSelection, sel_rows, ["id"])

    deal_rows = [
        {
            "id": E_DEAL + 1,
            "request_id": E_REQ + 1,
            "chosen_supplier_id": E_SUP + 1,
            "final_price": _d("325 200.00"),
            "outcome": DealOutcome.won,
            "closed_at": _ago(days=1, hours=2),
            "source_quote_id": E_QUOTE + 1,
            "purchased_qty": 3,
            "client_unit_price": _d("114 900.00"),
            "recorded_by_employee_id": staff_id,
            "selection_id": E_SEL + 1,
        },
        {
            "id": E_DEAL + 2,
            "request_id": E_REQ + 12,
            "chosen_supplier_id": E_SUP + 1,
            "final_price": _d("228 000.00"),
            "outcome": DealOutcome.lost,
            "closed_at": _ago(days=3),
            "source_quote_id": E_QUOTE + 12,
            "purchased_qty": 2,
            "client_unit_price": _d("121 400.00"),
            "override_reason": "клиент отказался по срокам",
            "recorded_by_employee_id": E_EMP + 2,
            "selection_id": E_SEL + 5,
        },
        {
            # Выкуп «сегодня»: без него плитка «Выкуплено сегодня» на обзоре пустая.
            "id": E_DEAL + 3,
            "request_id": E_REQ + 7,
            "chosen_supplier_id": E_SUP + 2,
            "final_price": _d("86 000.00"),
            "outcome": DealOutcome.won,
            "closed_at": _now(),
            "source_quote_id": E_QUOTE + 9,
            "purchased_qty": 2,
            "client_unit_price": _d("93 400.00"),
            "recorded_by_employee_id": staff_id,
        },
    ]
    await _upsert(session, Deal, deal_rows, ["id"])


# -------------------------------------------------------------------- прайс


def _draft_items() -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Деньги —plain-строки без разделителей: фронтенд форматирует только их."""
    approved = [
        {"sku_key": "iphone-16-pro-256-titanium", "title": "iPhone 16 Pro 256 ГБ, титан", "our_price": "114900.00", "currency": "RUB", "qty": 3},
        {"sku_key": "iphone-15-128-black", "title": "iPhone 15 128 ГБ, чёрный", "our_price": "65400.00", "currency": "RUB", "qty": 5},
        {"sku_key": "macbook-air-13-m3-512-midnight", "title": "MacBook Air 13 M3 512 ГБ, полночный синий", "our_price": "109700.00", "currency": "RUB", "qty": 2},
        {"sku_key": "ipad-10-64-space-grey", "title": "iPad 10 64 ГБ Wi-Fi, серый", "our_price": "36400.00", "currency": "RUB", "qty": 4},
        {"sku_key": "airpods-pro-2-usb-c", "title": "AirPods Pro 2 USB-C", "our_price": "21300.00", "currency": "RUB", "qty": 6},
        {"sku_key": "jackery-explorer-300", "title": "Jackery Explorer 300", "our_price": "27100.00", "currency": "RUB", "qty": 1},
    ]
    pending = [
        {"sku_key": "samsung-galaxy-s24-ultra-512", "title": "Samsung Galaxy S24 Ultra 512 ГБ, титан", "our_price": "93400.00", "currency": "RUB", "purchase": "89200.00", "markup": "4200.00", "needs_review": True, "parse_method": "llm", "signature": "s24u-512-ti"},
        {"sku_key": "apple-watch-series-10-46-midnight", "title": "Apple Watch Series 10 46 мм, полуночный", "our_price": "42900.00", "currency": "RUB", "purchase": "39500.00", "markup": "3400.00", "parse_method": "llm", "signature": "aw10-46-mi"},
        {"sku_key": "iphone-15-128-black", "title": "iPhone 15 128 ГБ, чёрный", "our_price": "66100.00", "currency": "RUB", "purchase": "61400.00", "markup": "4700.00", "is_duplicate": True, "duplicate_of": "iphone-15-128-black", "needs_review": True, "parse_method": "regex", "signature": "ip15-128-blk"},
        {"sku_key": "charger-96w-usb-c", "title": "Блок питания 96 Вт USB-C", "our_price": "5900.00", "currency": "RUB", "purchase": "4800.00", "markup": "1100.00", "parse_method": "llm", "signature": "psu-96w"},
    ]
    rejected = [
        {"sku_key": "compressor-12v-auto", "title": "Компрессор 12 В автомобильный", "our_price": "4300.00", "currency": "RUB", "purchase": "4500.00", "markup": "-200.00", "needs_review": True, "parse_method": "regex", "raw_text": "компрессор 12в 4500"},
        {"sku_key": "mac-mini-m4-256-silver", "title": "Mac mini M4 16/256", "our_price": "67800.00", "currency": "RUB", "purchase": "63500.00", "markup": "4300.00", "parse_method": "llm", "signature": "mm4-256"},
        {"sku_key": "iphone-17-pro-max-512-desert", "title": "iPhone 17 Pro Max 512 ГБ, пустынный", "our_price": "139900.00", "currency": "RUB", "purchase": "131500.00", "markup": "8400.00", "parse_method": "llm", "signature": "ip17pm-512-de"},
    ]
    return approved, pending, rejected


async def _seed_price_drafts(session: AsyncSession, people: dict[str, int]) -> None:
    approved, pending, rejected = _draft_items()
    approved_sources = [
        {
            "sku_key": item["sku_key"],
            "title": item["title"],
            "supplier_id": E_SUP + 1,
            "our_price": item["our_price"],
            "channel": "Техно-Опт @tehno_opt_price",
            "purchase": "108400.00" if i == 0 else "61400.00",
            "alt_channel": "Mobile Distribution @md_price" if i == 0 else None,
            "alt_purchase": "110000.00" if i == 0 else None,
            "source": "llm",
            "markup": "6500.00" if i == 0 else "4000.00",
        }
        for i, item in enumerate(approved)
    ]
    pending_sources = [
        {
            "sku_key": item["sku_key"],
            "title": item["title"],
            "supplier_id": E_SUP + 2,
            "our_price": item["our_price"],
            "channel": "Mobile Distribution @md_price",
            "purchase": item.get("purchase"),
            "alt_channel": "Техно-Опт @tehno_opt_price" if i == 0 else None,
            "alt_purchase": "90100.00" if i == 0 else None,
            "source": item.get("parse_method", "llm"),
            "markup": item.get("markup"),
        }
        for i, item in enumerate(pending)
    ]
    rows = [
        {
            "id": E_DRAFT + 1,
            "generated_at": _ago(hours=9),
            "items": approved,
            "review_sources": approved_sources,
            "status": "approved",
            "approved_by": people["staff_id"],
            "approved_by_telegram_id": people["staff_tg"],
            "approved_at": _ago(hours=8),
        },
        {
            "id": E_DRAFT + 2,
            "generated_at": _ago(hours=2),
            "items": pending,
            "review_sources": pending_sources,
            "status": "pending",
            "approved_by": None,
            "approved_by_telegram_id": None,
            "approved_at": None,
        },
        {
            "id": E_DRAFT + 3,
            "generated_at": _ago(days=2),
            "items": rejected,
            "review_sources": [],
            "status": "rejected",
            "approved_by": None,
            "approved_by_telegram_id": people["staff_tg"],
            "approved_at": None,
        },
    ]
    await _upsert(session, PriceListDraft, rows, ["id"])


# ------------------------------------------------------------------ беседы

CONVERSATIONS: dict[int, list[tuple[str, str, str]]] = {
    CHAT_GROUPS[0]: [
        ("inbound", "9 000 000 051", "Добрый день! Нужны iPhone 16 Pro 256, титан, 3 шт. Сориентируйте по цене и сроку."),
        ("outbound", "sent", "Приняли запрос. Уточняем наличие и цену у поставщиков, вернёмся в течение часа."),
        ("inbound", "9 000 000 051", "И ещё AirPods Pro 2 — 6 штук, если можно одним счётом."),
        ("outbound", "sent", "Посчитаем вместе. По наушникам подтвержу цену отдельно — они идут отдельной партией."),
        ("outbound", "sent", "Цена по заявке №940001: iPhone 16 Pro 256 ГБ, титан — 114 900 ₽/шт, срок 3–4 дня. Оплата по счёту."),
        ("inbound", "9 000 000 051", "Дороговато. В прошлый раз было 109 000."),
        ("outbound", "sent", "Проверю альтернативные каналы и вернусь с обновлением. Курс и партия влияют на цену."),
        ("inbound", "9 000 000 052", "Это Марина, логистика. Счёт на 3 шт пришлите на почту, пожалуйста."),
    ],
    CHAT_GROUPS[1]: [
        ("inbound", "9 000 000 061", "Нужен iPad 10 64 ГБ — 4 шт и Mac mini M4 — 2 шт на офис."),
        ("outbound", "sent", "Запрос принял. Пакет позиций на проверке, цены придут одним сообщением."),
        ("outbound", "sent", "Готово: iPad 10 64 ГБ — 36 400 ₽/шт, Mac mini M4 — 67 800 ₽/шт. Срок 5 дней."),
        ("inbound", "9 000 000 061", "Mac mini возьмём, iPad переносим на следующую неделю."),
        ("outbound", "pending", "Хорошо, iPad снимаем с этой заявки. По Mac mini выставлю счёт."),
        ("inbound", "9 000 000 061", "И проверьте, пожалуйста, цену на блок питания 96 Вт — была 5 400."),
    ],
}


async def _seed_conversations(session: AsyncSession, people: dict[str, int]) -> None:
    rows: list[dict[str, object]] = []
    outbox: list[dict[str, object]] = []
    n = 0
    ordered = list(CONVERSATIONS.items())
    for group_index, (chat_id, messages) in enumerate(ordered, start=1):
        for index, (direction, marker, text_body) in enumerate(messages):
            n += 1
            sent_at = _ago(days=len(messages) - index, hours=index % 4)
            row: dict[str, object] = {
                "id": E_CMSG + n,
                "chat_id": chat_id,
                "client_group_id": E_GROUP + group_index,
                "direction": direction,
                "text": text_body,
                "sent_at": sent_at,
            }
            if direction == "inbound":
                row["from_telegram_id"] = int(marker.replace(" ", ""))
                row["tg_message_id"] = 700_000_000 + n
            else:
                row["actor_telegram_id"] = people["staff_tg"]
                row["dedupe_key"] = f"demo:out:{n}"
                delivered = marker == "sent"
                if delivered:
                    row["tg_message_id"] = 800_000_000 + n
                outbox.append(
                    {
                        "id": E_OUT + n,
                        "dedupe_key": f"demo:outbox:{n}",
                        "chat_id": chat_id,
                        "kind": "client_price" if "₽" in text_body else "staff_notice",
                        "text": text_body,
                        "status": "sent" if delivered else "pending",
                        "attempts": 1 if delivered else 0,
                        "next_attempt_at": sent_at,
                        "tg_message_id": (800_000_000 + n) if delivered else None,
                        "created_at": sent_at,
                        "sent_at": sent_at if delivered else None,
                    }
                )
            rows.append(row)
    await _upsert(session, ClientGroupMessage, rows, ["id"])
    await _upsert(session, TelegramOutbox, outbox, ["id"])

    first_group_end = E_CMSG + len(CONVERSATIONS[CHAT_GROUPS[0]])
    second_group_start = E_CMSG + len(CONVERSATIONS[CHAT_GROUPS[0]]) + 1
    reads = [
        # Владелец прочитал всё, сотрудник — нет: бейдж непрочитанного виден сразу.
        {"actor_telegram_id": people["owner_tg"], "chat_id": CHAT_GROUPS[0],
         "last_read_message_id": first_group_end, "updated_at": _ago(minutes=20)},
        {"actor_telegram_id": people["staff_tg"], "chat_id": CHAT_GROUPS[0],
         "last_read_message_id": E_CMSG + 4, "updated_at": _ago(hours=5)},
        {"actor_telegram_id": people["owner_tg"], "chat_id": CHAT_GROUPS[1],
         "last_read_message_id": second_group_start, "updated_at": _ago(hours=2)},
    ]
    await _upsert(session, ClientGroupRead, reads, ["actor_telegram_id", "chat_id"])


async def _seed_failures(session: AsyncSession) -> None:
    inbox = [
        {
            "id": E_IN + 1,
            "tg_update_id": 550_000_001,
            "payload": {"update_id": 550_000_001, "message": {"message_id": 4311, "text": "цена?"}},
            "status": "dead",
            "attempts": 5,
            "next_attempt_at": _ago(minutes=30),
            "last_error": "UndefinedColumn: column quotes.confidence does not exist",
            "created_at": _ago(hours=6),
            "processed_at": None,
        },
        {
            "id": E_IN + 2,
            "tg_update_id": 550_000_002,
            "payload": {"update_id": 550_000_002, "callback_query": {"id": "cb_demo_2", "data": "recheck:940006"}},
            "status": "dead",
            "attempts": 4,
            "next_attempt_at": _ago(minutes=12),
            "last_error": "Telegram API 429: too many requests, retry_after=35",
            "created_at": _ago(hours=3),
            "processed_at": None,
        },
        {
            "id": E_IN + 3,
            "tg_update_id": 550_000_003,
            "payload": {"update_id": 550_000_003, "message": {"message_id": 4312, "text": "ок, берём"}},
            "status": "done",
            "attempts": 1,
            "next_attempt_at": _ago(days=1),
            "last_error": None,
            "created_at": _ago(days=1),
            "processed_at": _ago(days=1, minutes=-40),
        },
    ]
    await _upsert(session, WebhookInbox, inbox, ["tg_update_id"])

    outbox = [
        {
            "id": E_OUT + 501,
            "dedupe_key": "demo:dead:1",
            "chat_id": CHAT_GROUPS[0],
            "request_id": E_REQ + 4,
            "kind": "client_price",
            "text": "Цена по заявке №940004: iPad 10 64 ГБ — 36 400 ₽/шт.",
            "status": "dead",
            "attempts": 6,
            "next_attempt_at": _ago(minutes=8),
            "last_error": "Bad Request: chat not found",
            "created_at": _ago(hours=4),
            "sent_at": None,
        },
        {
            "id": E_OUT + 502,
            "dedupe_key": "demo:uncertain:1",
            "chat_id": CHAT_GROUPS[1],
            "request_id": E_REQ + 7,
            "kind": "ask",
            "text": "Здравствуйте! Подскажите цену и срок: Samsung Galaxy S24 Ultra 512 ГБ, 2 шт.",
            "status": "uncertain",
            "attempts": 3,
            "next_attempt_at": _ago(minutes=25),
            "last_error": "HTTP timeout while sending; доставка не подтверждена",
            "created_at": _ago(hours=2),
            "sent_at": None,
        },
        {
            "id": E_OUT + 503,
            "dedupe_key": "demo:failed:1",
            "chat_id": CHAT_GROUPS[1],
            "kind": "staff_notice",
            "text": "Прайс собран: 24 позиции, 3 на проверке.",
            "status": "failed",
            "attempts": 2,
            "next_attempt_at": _ago(minutes=3),
            "last_error": "Forbidden: bot is not a member of the chat",
            "created_at": _ago(hours=1),
            "sent_at": None,
        },
    ]
    await _upsert(session, TelegramOutbox, outbox, ["dedupe_key"])


async def _seed_rfq(session: AsyncSession) -> None:
    """Очередь привязки ответов поставщика: экран виден только при SUPPLIER_RFQ_ENABLED."""
    messages = [
        {
            "id": E_MIN + 1,
            "request_id": None,
            "supplier_id": E_SUP + 1,
            "tg_message_id": 910_000_001,
            "chat_id": TG_SUPPLIER[0],
            "raw_text": "iPhone 16 Pro 256 титан — 108 400 за штуку, 3 в наличии, срок 2 дня.",
            "bind_method": "none",
            "bind_status": "pending_binding",
            "bind_score": None,
            "received_at": _ago(minutes=40),
        },
        {
            "id": E_MIN + 2,
            "request_id": E_REQ + 4,
            "supplier_id": E_SUP + 2,
            "tg_message_id": 910_000_002,
            "chat_id": TG_SUPPLIER[1],
            "raw_text": "iPad 10 64 — 47 800 ₽, последние 4 шт. MacBook нет в наличии.",
            "bind_method": "single_candidate",
            "bind_status": "bound",
            "bind_score": 0.93,
            "received_at": _ago(hours=5),
        },
        {
            "id": E_MIN + 3,
            "request_id": None,
            "supplier_id": E_SUP + 3,
            "tg_message_id": 910_000_003,
            "chat_id": TG_SUPPLIER[2],
            "raw_text": "по заявке скидка 3% если сразу 5 коробок",
            "bind_method": "none",
            "bind_status": "pending_binding",
            "bind_score": None,
            "received_at": _ago(hours=1),
        },
    ]
    await _upsert(session, MessageIn, messages, ["id"])

    items = [
        {
            "id": E_ITEM + 1,
            "message_in_id": E_MIN + 1,
            "line_no": 1,
            "raw_text": "iPhone 16 Pro 256 титан — 108 400 за штуку",
            "parsed_json": {"price": "108400.00", "qty": 3, "candidate_request_ids": [E_REQ + 1, E_REQ + 901]},
            "parsed_price": _d("108 400.00"),
            "parse_method": "llm",
            "bind_status": "pending",
            "confidence": 0.88,
            "created_at": _ago(minutes=40),
        },
        {
            "id": E_ITEM + 2,
            "message_in_id": E_MIN + 2,
            "line_no": 1,
            "raw_text": "iPad 10 64 — 47 800 ₽",
            "parsed_json": {"price": "47800.00", "qty": 4, "candidate_request_ids": [E_REQ + 4]},
            "parsed_price": _d("47 800.00"),
            "parse_method": "llm",
            "bind_status": "bound",
            "bind_method": "single_candidate",
            "request_id": E_REQ + 4,
            "confidence": 0.93,
            "created_at": _ago(hours=5),
            "resolved_at": _ago(hours=5),
        },
        {
            "id": E_ITEM + 3,
            "message_in_id": E_MIN + 3,
            "line_no": 1,
            "raw_text": "по заявке скидка 3% если сразу 5 коробок",
            "parsed_json": {"candidate_request_ids": [E_REQ + 2, E_REQ + 6]},
            "parsed_price": None,
            "parse_method": "llm",
            "bind_status": "pending",
            "confidence": 0.41,
            "conflict_reason": "низкая уверенность: цена не распознана",
            "created_at": _ago(hours=1),
        },
    ]
    await _upsert(session, SupplierMessageItem, items, ["id"])


# ---------------------------------------------------------------------- снос


async def _reset(session: AsyncSession) -> None:
    """Только демо-строки: боевые заявки, whitelist и наценки не трогаем."""
    tables = [
        (Deal, "id", E_DEAL),
        (RequestPriceSelection, "id", E_SEL),
        (Quote, "id", E_QUOTE),
        (SupplierMessageItem, "id", E_ITEM),
        (MessageIn, "id", E_MIN),
        (Request, "id", E_REQ),
        (RequestBatch, "id", E_BATCH),
        (ClientGroupMessage, "id", E_CMSG),
        (TelegramOutbox, "id", E_OUT),
        (WebhookInbox, "id", E_IN),
        (PriceListDraft, "id", E_DRAFT),
        (PricePublishChannel, "id", E_PUB),
        (BusinessConnection, "id", E_BIZ),
        (ClientGroupAssignment, "employee_id", E_EMP),
        (ClientGroup, "id", E_GROUP),
        (Supplier, "id", E_SUP),
        (Employee, "id", E_EMP),
    ]
    for model, column, base in tables:
        await session.execute(delete(model).where(getattr(model, column) >= base))
    await session.execute(delete(ClientGroupRead).where(ClientGroupRead.chat_id.in_(CHAT_GROUPS)))
    await session.execute(delete(PendingChat).where(PendingChat.chat_id.in_(CHAT_PENDING + TG_PENDING)))
    await session.execute(delete(ClientGroupMessage).where(ClientGroupMessage.chat_id.in_(CHAT_GROUPS)))
    await session.execute(delete(TelegramOutbox).where(TelegramOutbox.chat_id.in_(DEMO_CHAT_IDS)))
    await session.execute(delete(Owner).where(Owner.telegram_id.in_(TG_STAFF)))


# --------------------------------------------------------------------- main


async def seed(reset: bool) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        if reset:
            await _reset(session)
            await session.commit()
        people = await _seed_people(session)
        await _seed_requests(session, people)
        await _seed_batches(session, people)
        await _seed_conversations(session, people)
        await _seed_prices(session, people)
        await _seed_price_drafts(session, people)
        await _seed_failures(session)
        await _seed_rfq(session)
        for table in (
            "employees", "suppliers", "client_groups", "request_batches", "requests",
            "quotes", "request_price_selections", "deals", "price_list_drafts",
            "price_publish_channels", "client_group_messages", "telegram_outbox",
            "webhook_inbox", "business_connections", "messages_in", "supplier_message_items",
        ):
            await _resync_sequence(session, table)
        await session.commit()
    await engine.dispose()


def main() -> None:
    if os.environ.get("MINIAPP_DEMO_SEED") != "1":
        raise SystemExit(
            "seed_demo_miniapp: отказ. Задайте MINIAPP_DEMO_SEED=1 только на показ-стенде. "
            "На боевой базе скрипт не запускать."
        )
    parser = argparse.ArgumentParser(description="Демо-данные мини-аппа для показ-стенда")
    parser.add_argument("--reset", action="store_true", help="удалить демо-строки перед наполнением")
    args = parser.parse_args()
    asyncio.run(seed(args.reset))
    print("seed_demo_miniapp: готово")


if __name__ == "__main__":
    main()
