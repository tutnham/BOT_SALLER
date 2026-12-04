"""Labels of the persistent reply keyboard for owners and employees."""

from __future__ import annotations

from typing import Any

OWNER_MENU = "Меню"
OWNER_REQUESTS = "Заявки"
OWNER_REPORT_DAY = "Отчёт за день"
OWNER_REPORT_WEEK = "Отчёт за неделю"
OWNER_PURCHASE_REPORT = "Закупки"
OWNER_MARKUP = "Наценки"

EMP_MENU = "Меню"
EMP_NEW_REQUEST = "Новый запрос"
EMP_MY_REQUESTS = "Мои заявки"
EMP_PENDING_REPLIES = "Неразобранные ответы"
EMP_COLLECTED_PRICES = "Собранные цены"
HELP_BUTTON = "Помощь"

OWNER_BUTTONS = frozenset(
    {
        OWNER_MENU,
        OWNER_REQUESTS,
        OWNER_REPORT_DAY,
        OWNER_REPORT_WEEK,
        OWNER_PURCHASE_REPORT,
        OWNER_MARKUP,
        HELP_BUTTON,
    }
)
EMPLOYEE_BUTTONS = frozenset(
    {
        EMP_MENU,
        EMP_NEW_REQUEST,
        EMP_MY_REQUESTS,
        EMP_PENDING_REPLIES,
        EMP_COLLECTED_PRICES,
        HELP_BUTTON,
    }
)

_OWNER_COMMANDS: list[dict[str, str]] = [
    {"command": "menu", "description": "Главное меню"},
    {"command": "report", "description": "Отчёт за день"},
    {"command": "help", "description": "Как пользоваться ботом"},
]
_EMPLOYEE_COMMANDS: list[dict[str, str]] = [
    {"command": "menu", "description": "Меню"},
    {"command": "help", "description": "Как пользоваться ботом"},
    {"command": "status", "description": "Статус заявки"},
    {"command": "cancel", "description": "Отменить заявку"},
]


def home_rows(role: str, rfq_enabled: bool) -> list[list[str]]:
    """Единственная раскладка постоянной клавиатуры."""
    if role == "owner":
        return [
            [OWNER_MENU, OWNER_REQUESTS],
            [OWNER_REPORT_DAY, OWNER_PURCHASE_REPORT],
            [OWNER_MARKUP, HELP_BUTTON],
        ]
    rows = [
        [EMP_NEW_REQUEST, EMP_MY_REQUESTS],
        [EMP_COLLECTED_PRICES, HELP_BUTTON],
    ]
    if rfq_enabled:
        rows.append([EMP_PENDING_REPLIES])
    return rows


def home_keyboard(role: str, rfq_enabled: bool) -> dict[str, Any]:
    from app.telegram.keyboards import reply_keyboard

    return reply_keyboard(home_rows(role, rfq_enabled))


def bot_commands(role: str) -> list[dict[str, str]]:
    if role == "owner":
        return list(_OWNER_COMMANDS)
    return list(_EMPLOYEE_COMMANDS)
