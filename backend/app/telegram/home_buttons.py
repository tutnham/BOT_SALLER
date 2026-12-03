"""Labels of the persistent reply keyboard for owners and employees."""

OWNER_MENU = "Меню"
OWNER_REPORT_DAY = "Отчёт за день"
OWNER_REPORT_WEEK = "Отчёт за неделю"
OWNER_PURCHASE_REPORT = "Закупки"
OWNER_MARKUP = "Наценки"

EMP_MENU = "Меню"
EMP_NEW_REQUEST = "Новый запрос"
EMP_MY_REQUESTS = "Мои заявки"
EMP_PENDING_REPLIES = "Неразобранные ответы"
EMP_COLLECTED_PRICES = "Собранные цены"

OWNER_BUTTONS = frozenset(
    {
        OWNER_MENU,
        OWNER_REPORT_DAY,
        OWNER_REPORT_WEEK,
        OWNER_PURCHASE_REPORT,
        OWNER_MARKUP,
    }
)
EMPLOYEE_BUTTONS = frozenset(
    {
        EMP_MENU,
        EMP_NEW_REQUEST,
        EMP_MY_REQUESTS,
        EMP_PENDING_REPLIES,
        EMP_COLLECTED_PRICES,
    }
)
