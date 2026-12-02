"""Русские подписи мини-аппа.

Навигация и действия берутся теми же словами, что и в клавиатуре бота: три кнопки
сотрудника импортируются прямо из ``app.telegram.home_buttons`` (их текст сверяется
в вебхуке, и расхождение сломало бы бота), остальные — литералы из ``admin_menu``;
совпадение проверяет ``tests/test_miniapp_labels_match_bot.py``.
"""

from __future__ import annotations

from typing import Any

from app.telegram.home_buttons import (
    EMP_MY_REQUESTS,
    EMP_NEW_REQUEST,
    EMP_PENDING_REPLIES,
    OWNER_PURCHASE_REPORT,
    OWNER_REPORT_DAY,
    OWNER_REPORT_WEEK,
)

# Подписи, которые обязаны совпадать с текстами бота.
BOT_LABELS: dict[str, str] = {
    "new_request": EMP_NEW_REQUEST,
    "my_requests": EMP_MY_REQUESTS,
    "pending_replies": EMP_PENDING_REPLIES,
    "requests": "Заявки",
    "conversations": "Клиентские беседы",
    "pending_chats": "Новые чаты",
    "price": "Прайс",
    "reports": "Отчёты",
    "suppliers": "Поставщики",
    "employees": "Сотрудники",
    "markups": "Наценки",
    "dlq": "Ошибки системы",
    "business": "Business",
    "recheck": "Перепроверить",
    "bargain": "Торг",
    "deal": "Зафиксировать сделку",
    "cancel": "Отменить заявку",
    "lookup": "Найти цену в прайсе",
    "cheaper": "Отправить новую цену",
    "prices": "Все цены",
    "refresh": "Обновить",
    "report_day": OWNER_REPORT_DAY,
    "report_week": OWNER_REPORT_WEEK,
    "purchases": OWNER_PURCHASE_REPORT,
    "back": "Назад",
    "bind_supplier": "Поставщик",
    "bind_client": "Клиенты",
    "ignore": "Игнор",
    "retry": "Повторить",
    "close": "Закрыть без повтора",
}

# Общие фразы интерфейса: их нет в клавиатуре бота, поэтому сверка не требуется.
UI_TEXTS: dict[str, str] = {
    "loading": "Загрузка…",
    "empty": "Здесь пока ничего нет.",
    "empty_conversation": "Сообщений нет: бот видит переписку только с момента подключения.",
    "error": "Не удалось выполнить. Попробуйте ещё раз.",
    "item_gone": "Эта позиция уже разобрана.",
    "not_found": "Ничего не найдено.",
    "confirm_cancel": "Отменить заявку? Клиенту уйдёт уведомление об отмене.",
    "confirm_deal": "Закрыть заявку сделкой?",
    "confirm_close_dlq": "Закрыть ошибку без повтора?",
    "saved": "Готово.",
    "access_denied": "Доступ к мини-приложению только для сотрудников сервиса.",
    "sign_in": "Откройте мини-приложение из меню бота.",
    "staff_action_required": "Действие выполняет сотрудник: войдите в мини-апп под своей учётной записью сотрудника.",
    "group_required": "Выберите клиентскую группу — заявки создаются от её имени.",
    "parser_unavailable": "Парсер недоступен. Проверь статус парсера в разделе «Ошибки системы».",
    "replayed": "Повтор поставлен в очередь.",
    "closed": "Закрыто без повтора.",
    "row_closed": "Строка уже закрыта.",
    # Слова интерфейса, которых нет в клавиатуре бота: их не с чем сверять,
    # но во фронтенде они не захардкожены — экран берёт их из /session.
    "create": "Создать заявку",
    "send": "Отправить",
    "add": "Добавить",
    "apply": "Применить",
    "run_morning": "Запустить утренний прайс",
    "manual_price": "Задать цену вручную",
    "supplier": "Поставщик",
    "status": "Статус",
    "price": "Цена",
    "qty": "Количество",
    "client_group": "Клиентская группа",
    "employee": "Сотрудник",
    "toggle_off": "Выключить",
    "toggle_on": "Включить",
    "delete": "Удалить",
    "bind": "Привязать",
    "parser": "Парсер",
    "parser_channels": "Каналы парсера",
    "publish_channels": "Каналы публикации",
    "supplier_bots": "Боты поставщика",
    "scope_all": "Все",
    "scope_mine": "Мои",
    "ready": "Готов",
    "not_ready": "Не готов",
    "inactive": "Выключен",
    "source_text": "Текст заявки",
    "target_price": "Целевая цена",
    "hours": "Через сколько часов",
    "channel": "Канал",
    "chat": "Чат",
    "request_number": "Номер заявки",
    "unsaved": "Есть несохранённый текст — выйти без отправки?",
    "result_empty": "Сервис вернул пустой ответ.",
    "confirm_replay": "Повторить эту доставку?",
    "telegram_id": "Telegram ID",
    "undelivered": "не доставлено",
    "queue_inbox": "Входящие",
    "queue_outbox": "Исходящие",
    "batch_created": "Собран пакет позиций: откройте его, чтобы отправить.",
    "name": "Имя",
    "confirm_delete": "Удалить сотрудника? Его доступ к мини-приложению пропадёт сразу.",
}


def nav_for(role: str, flags: dict[str, Any]) -> list[dict[str, str]]:
    """Меню собирается из флагов бота, а не из догадок фронтенда."""
    rfq_on = bool(flags.get("supplier_rfq_enabled"))
    items = [
        {"key": "requests", "label": BOT_LABELS["my_requests"] if role != "owner" else BOT_LABELS["requests"]},
        {"key": "new", "label": BOT_LABELS["new_request"]},
        {"key": "conversations", "label": BOT_LABELS["conversations"]},
    ]
    if rfq_on:
        items.append({"key": "pending", "label": BOT_LABELS["pending_replies"]})
    if role == "owner":
        items.extend(
            [
                {"key": "pending_chats", "label": BOT_LABELS["pending_chats"]},
                {"key": "price", "label": BOT_LABELS["price"]},
                {"key": "reports", "label": BOT_LABELS["reports"]},
                {"key": "suppliers", "label": BOT_LABELS["suppliers"]},
                {"key": "employees", "label": BOT_LABELS["employees"]},
                {"key": "markups", "label": BOT_LABELS["markups"]},
                {"key": "dlq", "label": BOT_LABELS["dlq"]},
            ]
        )
        if rfq_on:
            items.append({"key": "business", "label": BOT_LABELS["business"]})
    return items


def payload() -> dict[str, Any]:
    return {"labels": BOT_LABELS, "ui": UI_TEXTS}
