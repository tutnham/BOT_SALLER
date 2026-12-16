"""Каждая русская подпись мини-аппа уже есть в клавиатуре бота.

Экран не имеет права придумывать свои названия действий: совпадение проверяется по
исходникам хендлеров, а не по памяти автора.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.miniapp import labels

BACKEND_ROOT = Path(__file__).resolve().parents[1]
BOT_SOURCES = [
    BACKEND_ROOT / "app/telegram/home_buttons.py",
    BACKEND_ROOT / "app/handlers/admin_menu.py",
    BACKEND_ROOT / "app/handlers/employee_commands.py",
    BACKEND_ROOT / "app/handlers/employee_home.py",
    BACKEND_ROOT / "app/services/request_card_service.py",
    BACKEND_ROOT / "app/services/reprice_service.py",
]


def _corpus() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in BOT_SOURCES if path.exists())


def test_all_bot_sources_exist() -> None:
    for path in BOT_SOURCES:
        assert path.exists(), path


def test_every_label_appears_in_bot_source() -> None:
    corpus = _corpus()
    missing = {key: value for key, value in labels.BOT_LABELS.items() if value not in corpus}
    assert missing == {}


def test_three_employee_buttons_come_from_home_buttons() -> None:
    from app.telegram import home_buttons

    assert labels.BOT_LABELS["new_request"] == home_buttons.EMP_NEW_REQUEST
    assert labels.BOT_LABELS["my_requests"] == home_buttons.EMP_MY_REQUESTS
    assert labels.BOT_LABELS["pending_replies"] == home_buttons.EMP_PENDING_REPLIES


def test_owner_nav_matches_home_buttons_reports() -> None:
    from app.telegram import home_buttons

    owner = labels.nav_for("owner", {"supplier_rfq_enabled": True})
    keys = {item["key"] for item in owner}
    assert {"price", "reports", "dlq", "suppliers", "employees", "markups"} <= keys
    assert labels.BOT_LABELS["report_day"] == home_buttons.OWNER_REPORT_DAY
    assert labels.BOT_LABELS["report_week"] == home_buttons.OWNER_REPORT_WEEK
    assert labels.BOT_LABELS["purchases"] == home_buttons.OWNER_PURCHASE_REPORT


def test_frontend_has_no_russian_literals() -> None:
    """Подписи приходят с сервера: в app.js русских строк быть не должно.

    Комментарии — русские, как во всём репозитории, поэтому проверяется только код
    после вырезания блоков ``/* */`` и строк-комментариев ``//``.
    """
    script = BACKEND_ROOT / "app/miniapp/web/app.js"
    if not script.exists():
        return
    text = script.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    code = re.sub(r"^[ \t]*//.*$", "", code, flags=re.M)
    cyrillic = [line for line in code.splitlines() if any("а" <= ch <= "я" for ch in line.lower())]
    assert cyrillic == []


def test_frontend_only_asks_for_known_label_keys() -> None:
    """Каждый L("…")/U("…") в app.js существует на сервере: экран не показывает ключ."""
    script = BACKEND_ROOT / "app/miniapp/web/app.js"
    if not script.exists():
        return
    text = script.read_text(encoding="utf-8")
    used = {
        "labels": set(re.findall(r'\bL\("([a-z_]+)"\)', text)),
        "ui": set(re.findall(r'\bU\("([a-z_]+)"\)', text)),
    }
    missing = sorted(
        f"{table}:{key}"
        for table, keys in used.items()
        for key in keys
        if key not in getattr(labels, "BOT_LABELS" if table == "labels" else "UI_TEXTS")
    )
    assert missing == []


def test_build_price_entry_lives_only_in_channels() -> None:
    """«Собрать актуальный прайс» — одна кнопка, и стоит она в разделе каналов."""
    script = BACKEND_ROOT / "app/miniapp/web/app.js"
    text = script.read_text(encoding="utf-8")
    drafts = text.split("async function screenPriceDrafts(")[1].split(
        "function syncSourceDirty("
    )[0]
    sources = text.split("async function screenPriceSources(")[1]
    assert "morning-price" not in drafts
    assert sources.count("morning-price") == 1
    assert text.count('U("run_morning")') == 1
    assert labels.UI_TEXTS["run_morning"] not in set(labels.BOT_LABELS.values())
