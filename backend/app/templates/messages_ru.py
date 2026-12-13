"""Pre-defined outgoing message templates (TECH DOC §10)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

TEMPLATES: dict[str, str] = {
    "ask": "Запрос #{request_id}: {source_text}",
    "bargain": (
        "По заявке #{request_id} — есть возможность сделать цену {target_price} ₽?\n"
        "Ответьте на это сообщение (reply)."
    ),
    "recheck": (
        "Уточните, пожалуйста, актуальна ли цена по заявке #{request_id}?\n"
        "Ответьте на это сообщение (reply)."
    ),
    "ask_empty": "Нужен текст запроса или reply на сообщение клиента",
    "ask_accepted": "Запрос принят",
    "ask_client_no_price": "Цены в прайсе нет",
    "ask_client_partial_no_price": "Не по всем позициям есть цена в прайсе",
    "ask_sent": "Запрос #{request_id} отправлен",
    "ask_price_list_answered": (
        "Запрос #{request_id}: цена из утверждённого прайса отправлена клиенту. "
        "Поставщикам запрос не отправлялся."
    ),
    "rfq_disabled": (
        "Рассылка поставщикам отключена (режим «цены из прайса»). "
        "Цена берётся из последнего утверждённого прайса — "
        "кнопка «Найти цену в прайсе» на карточке заявки."
    ),
    "ask_price_list_answered_multi": (
        "Запросы {request_ids}: цены из утверждённого прайса отправлены клиенту."
    ),
    "ask_lookup_miss": (
        "Цена в прайсе не найдена:\n{lines_block}"
    ),
    "ask_lookup_miss_line": "#{request_id}: {source_text}\nПричина: {reason_text}",
    "price_lookup_done": (
        "Заявка #{request_id}: цена из утверждённого прайса отправлена клиенту."
    ),
    "parser_price_sent": (
        "Заявка #{request_id}: цена из парсера с наценкой отправлена клиенту."
    ),
    "parser_price_missing": (
        "Заявка #{request_id}: в сегодняшних ценах парсера этой позиции нет."
    ),
    "parser_price_already": (
        "Заявка #{request_id}: цена клиенту уже отправлена."
    ),
    "parser_price_cheaper": "Есть дешевле: {price_text} — {supplier}",
    "price_lookup_again": "Заявка #{request_id}: цена всё ещё не найдена. {reason_text}",
    "deal_no_price_source": (
        "Заявка #{request_id}: источник цены из прайса не найден — "
        "укажите поставщика: /deal {request_id} <поставщик> <цена>"
    ),
    "cheaper_no_price": "Заявка #{request_id}: свежей цены в прайс-каналах нет.",
    "cheaper_no_better": "Заявка #{request_id}: цены ниже отправленной нет.",
    "cheaper_published_staff": (
        "Заявка #{request_id}: клиенту отправлена новая цена {price_text}."
    ),
    "cheaper_already": "Заявка #{request_id}: цена уже отправлена клиенту.",
    "cheaper_closed": "Заявка #{request_id} закрыта или отменена.",
    "cheaper_not_found": "Заявка #{request_id} не найдена.",
    "cheaper_stale": "Заявка #{request_id}: цена прайс-канала недоступна.",
    "cheaper_below_purchase": (
        "Заявка #{request_id}: цена ниже текущего закупа доступна только персоналу."
    ),
    "ask_sent_multi": "Запросы {request_ids} отправлены",
    "batch_preview": (
        "Заявка-пакет #{batch_id}\n"
        "Распознано: {recognized}\n"
        "Требуют проверки: {needs_review}\n"
        "Дубли: {duplicates}\n"
        "{items_block}"
    ),
    "batch_preview_item": "{line_no}. {source_text}{review_mark}",
    "batch_ask_supplier": (
        "Запрос #{batch_id}\n"
        "{lines_block}\n\n"
        "Укажите наличие и цену по каждой позиции."
    ),
    "batch_status_card": (
        "Заявка-пакет #{batch_id}\n"
        "Позиций: {items_total}\n"
        "Известна цена сегодня: {known_today}\n"
        "Ожидают поставщиков: {awaiting}\n"
        "Требуют проверки: {unresolved}\n"
        "Готовы к публикации: {ready}\n"
        "Без цены: {no_price}"
    ),
    "batch_client_header": "Прайс по заявке-пакету #{batch_id}",
    "batch_client_line": "{product} — {qty} шт. × {price_text}",
    "purchase_report_header": "<b>Закупки за {period_label}</b>",
    "purchase_report_positions": "Позиций: {count}",
    "purchase_report_empty": "<i>{empty_hint}</i>",
    "purchase_report_line": (
        "· {product} — {qty} шт. × {price}\n"
        "  клиенту {client_price} · маржа {margin}"
    ),
    "purchase_report_supplier_block": (
        "<b>{supplier_name}</b>\n{lines_block}\nИтого поставщику: {subtotal}"
    ),
    "purchase_report_grand_total": "<b>Общий итог: {total}</b>",
    "purchase_report_margin_total": "Маржа: {margin}",
    "purchase_report_truncated": "<i>ещё {count} позиций</i>",
    "supplier_review_card": (
        "Неразобранный ответ\n"
        "Поставщик: {supplier_name}\n"
        "{raw_line}\n"
        "Цена: {price_line}\n"
        "Атрибуты: {attrs_line}\n"
        "Конфликт: {conflict_line}\n"
        "Заявки: {candidates_line}\n"
        "Возраст: {age_minutes} мин"
        "{jev_line}"
    ),
    "supplier_price_corrected_employee": (
        "Заявка #{request_id}: поставщик исправил цену {old_price} → {new_price} "
        "(клиенту: {client_old} → {client_new})"
    ),
    "ask_no_suppliers": (
        "Заявка #{request_id}: нет поставщиков для категории «{category}». "
        "Оператор уведомлён."
    ),
    "ask_accepted_multi": (
        "Заявка принята, позиций: {count}. "
        "Нормализую позиции и рассылаю поставщикам — цены придут по мере ответов."
    ),
    "ask_delivery_zero": (
        "Заявка #{request_id}: RFQ не доставлен ни одному поставщику. "
        "Нажмите «Повторить рассылку» после устранения причины."
    ),
    "alert_suppliers_without_categories": (
        "Поставщики без категорий (рассылка пропущена): {names}"
    ),
    "alert_unknown_product_category": (
        "Заявка #{request_id}: не удалось определить категорию товара.\n{source_text}"
    ),
    "alert_no_suppliers_for_category": (
        "Заявка #{request_id}, категория {category}: нет подходящих поставщиков.\n"
        "{source_text}"
    ),
    "alert_unbound_supplier_message": (
        "Поставщик {supplier_label} прислал сообщение без привязки к заявке:\n"
        "{raw_text}\n\n"
        "К какой заявке отнести?\n{candidates_block}"
    ),
    "supplier_bot_feed_parsed": (
        "Бот поставщика @{source_label}: новое сообщение, цены разобраны в черновик.\n"
        "{full_text}"
    ),
    "supplier_bot_feed_unparsed": (
        "Бот поставщика @{source_label}: новое сообщение, позиций не получилось — нужен разбор.\n"
        "{full_text}"
    ),
    "alert_auto_bound_supplier_price": (
        "Поставщик {supplier_label} прислал цену без указания заявки:\n"
        "{raw_text}\n\n"
        "Отнёс к заявке #{request_id}: {request_label}\n"
        "Клиенту отправлено: {final_price} (цена поставщика {supplier_price})\n\n"
        "Если заявка не та — нажмите правильную:"
    ),
    "client_quote_withdrawn": (
        "Заявка #{request_id}: цена уточняется, предыдущее предложение неактуально."
    ),
    "markup_rules_list": "Наценки. Выберите категорию.",
    "markup_category": "Наценки · {category}. Выберите модель.",
    "markup_edit_prompt": "{rule_label} — {amount}\n{prices_block}",
    "markup_enter_amount": "Напишите новую наценку для «{rule_label}» числом, например 800.",
    "markup_rule_updated": "Наценка {rule_key} = {amount} ₽",
    "markup_rule_not_found": "Правило {rule_key} не найдено",
    "markup_add_enter_phrase": (
        "Напишите название товара для наценки, как в заявке.\n"
        "Пример: iPhone 18 Plus"
    ),
    "markup_add_enter_amount": (
        "Наценка для «{rule_label}». Напишите сумму в рублях, например 800."
    ),
    "markup_rule_created": (
        "Правило «{rule_label}» создано: +{amount} ₽ к закупке."
    ),
    "markup_new_product_prompt": (
        "В прайсе новая позиция: «{rule_label}».\n"
        "Добавить её в наценки? Выберите сумму или нажмите «Не добавлять».\n"
        "Пока сумма не выбрана, позиция в прайс на утверждение не попадает."
    ),
    "markup_product_declined": (
        "Позиция «{rule_label}» в наценки не добавлена."
    ),
    "markup_product_already_priced": (
        "Для «{rule_label}» наценка уже выбрана."
    ),
    "supplier_categories_list": "Категории поставщиков:\n{lines}",
    "supplier_category_updated": "Поставщик #{supplier_id}: категории {categories}",
    "bind_ok": "Сообщение привязано к заявке #{request_id}",
    "bind_already": "Сообщение уже привязано к заявке #{request_id}",
    "bind_failed": "Не удалось привязать: {reason}",
    "bind_unbound_ok": "Привязка снята, клиенту отправлена поправка",
    "bind_ignored_ok": "Сообщение отмечено как игнорируемое",
    "bind_stop_ok": (
        "Заявка #{request_id} остановлена. Новые цены к ней не привяжутся."
    ),
    "supplier_need_reply": (
        "Пожалуйста, ответьте на сообщение с номером заявки (#N)"
    ),
    "supplier_bind_confirm": "Это на {request_text}?",
    "supplier_bind_ambiguous": (
        "К какой заявке относится цена {price}?\n"
        "{candidate_lines}\n"
        "Нажмите кнопку или отправьте номер заявки: #{first_request_id}"
    ),
    "supplier_bind_gave_up": (
        "Не удалось привязать ответ к заявке. "
        "Ответьте reply на сообщение с номером заявки (#N)."
    ),
    "supplier_quote_parsed": (
        "По вашему запросу\n"
        "Цена: {price_text}"
    ),
    "supplier_quote_staff": (
        "Заявка #{request_id} · {supplier_label}\n"
        "Закуп: {purchase_price_text}\n"
        "Клиенту: {price_text}"
    ),
    "supplier_below_channel_price": (
        "Заявка #{request_id}: есть цена ниже, чем в прайсе.\n"
        "От: {supplier_label}\n"
        "Цена: {price_text}"
    ),
    "supplier_low_confidence_staff": (
        "Заявка #{request_id} · {supplier_label}\n"
        "Цена: —\n"
        "Комментарий: {raw_text}"
    ),
    "price_changed_staff": (
        "Заявка #{request_id} · {supplier_label}\n"
        "Цена для клиента: было {old_price} ₽, стало {new_price} ₽"
    ),
    "client_price_updated": (
        "Обновление по заявке #{request_id}\n"
        "Новая цена: {price_text}"
    ),
    "channel_price_offer": (
        "Заявка #{request_id} · цена из прайс-канала\n"
        "Позиция: {sku_text}\n"
        "Цена для клиента: {price_text}\n"
        "Отправить эту цену клиенту?"
    ),
    "better_late_price_employee": (
        "Заявка #{request_id}: появилась цена ниже уже отправленной клиенту.\n"
        "Расчётная цена для клиента: {client_price} ₽"
    ),
    "supplier_low_confidence": (
        "По вашему запросу · Заявка #{request_id}\n"
        "Цена: —\n"
        "Комментарий: {raw_text}"
    ),
    "deal_closed": (
        "Заявка #{request_id} закрыта. Поставщик: {supplier_label}. "
        "Цена: {final_price} ₽"
    ),
    "setprice_ok": (
        "Цена зафиксирована: заявка #{request_id}, поставщик {supplier_label}, "
        "{price} ₽"
    ),
    "status_summary": (
        "Заявка #{request_id}\n"
        "Статус: {status}\n"
        "Текст: {source_text}\n\n"
        "Предложения:\n{quotes_block}\n"
        "{deal_block}"
    ),
    "cancel_ok": "Заявка #{request_id} отменена",
    "purge_request_confirm": (
        "Заявка #{request_id} и все её сообщения/котировки/сделки "
        "будут безвозвратно удалены. Подтвердите?"
    ),
    "purge_request_ok": "Заявка #{request_id} удалена из БД.",
    "purge_request_not_found": "Заявка #{request_id} не найдена.",
    "purge_request_invalid": "Использование: /purge_request {id}",
    "purge_old_preview": (
        "Dry-run: будет удалено {count} заявок "
        "(cancelled/closed старше {days} дн.). ID: {ids}"
    ),
    "purge_old_done": "Удалено {count} заявок: {ids}",
    "purge_old_invalid": "Использование: /purge_old {days} [limit] [--confirm]",
    "purge_cancelled": "Удаление отменено.",
    "request_not_found": "Заявка #{request_id} не найдена",
    "supplier_not_found": "Поставщик #{supplier_id} не найден",
    "request_not_open": "Заявка #{request_id} уже закрыта или отменена",
    "deal_already_exists": "По заявке #{request_id} уже есть сделка",
    "invalid_command": "Неверный формат команды",
    "invalid_command_with_usage": "Неверный формат команды.\n{usage}",
    "access_denied": "Нет доступа",
    "miniapp_access_denied": "Доступ к мини-приложению только для сотрудников сервиса.",
    "bargain_sent": (
        "Торг по заявке #{request_id}: запрошена цена {target_price} ₽ "
        "у поставщика {supplier_label}"
    ),
    "bargain_not_allowed": (
        "Заявка #{request_id}: торг недоступен в статусе {status}"
    ),
    "bargain_no_quote": (
        "Заявка #{request_id}: нет предложений для торга"
    ),
    "bargain_supplier_unavailable": (
        "Заявка #{request_id}: поставщик недоступен для ЛС"
    ),
    "bargain_need_price": (
        "Укажите целевую цену для торга, например: "
        "«пройдём ли по цене ниже 82000 по #N»"
    ),
    "recheck_scheduled": (
        "Заявка #{request_id}: повторная проверка через {hours} ч "
        "(примерно {due_at})"
    ),
    "recheck_invalid_hours": (
        "Интервал повторной проверки должен быть от {min_hours} до "
        "{max_hours} часов"
    ),
    "recheck_skipped": (
        "Заявка #{request_id}: повторная проверка пропущена — "
        "нет доступного поставщика"
    ),
    "supplier_delivery_failed": (
        "Заявка #{request_id}: не доставлено ({kind}):\n{failed_block}"
    ),
    "admin_business_status": (
        "Telegram Business\n\n"
        "Подключения:\n{connections_block}\n\n"
        "Поставщики с business_dm:\n{suppliers_block}"
    ),
    "price_changed": (
        "Цена по заявке #{request_id} изменилась: было {old_price} ₽, "
        "стало {new_price} ₽"
    ),
    "price_received": "Прайс получен, обработаем при ближайшем утреннем прогоне",
    "price_draft_pending": (
        "Есть неутверждённый прайс #{draft_id}.\n"
        "/approve_price {draft_id}\n"
        "/reject_price {draft_id}"
    ),
    "price_draft": (
        "Черновик прайса #{draft_id}\n\n"
        "{items_block}\n\n"
        "/approve_price {draft_id}\n"
        "/reject_price {draft_id}"
    ),
    "price_draft_review": (
        "Происхождение цен #{draft_id}\n\n"
        "{items_block}\n\n"
        "Сообщение для проверки: закупы каналов не пересылайте."
    ),
    "price_list_published_html": "📋 <b>Прайс {date}</b>\n\n{groups_block}",
    "price_approved": "Прайс #{draft_id} утверждён и опубликован",
    "price_approved_queued": (
        "Прайс #{draft_id} утверждён, сообщение поставлено в очередь отправки"
    ),
    "price_rejected": "Прайс #{draft_id} отклонён",
    "price_draft_not_found": "Черновик прайса #{draft_id} не найден",
    "price_draft_already_processed": (
        "Черновик прайса #{draft_id} уже обработан"
    ),
    "owner_start_ok": (
        "Вы владелец.\n"
        "Внизу: «Меню», «Заявки», «Отчёт за день», «Закупки», «Наценки», «Помощь».\n"
        "«Меню» открывает разделы. «Отмена» на шаге ввода возвращает в меню."
    ),
    "admin_price_hub": (
        "Запустить сбор или открыть собранные цены.\n"
        "Каналы и парсер — ниже."
    ),
    "admin_reports_hub": "Отчёты: день, неделя и закупки.",
    "admin_people_hub": "Люди: клиентские беседы, поставщики и сотрудники.",
    "admin_settings_hub": "Настройки: наценки и ошибки системы.",
    "employee_start_ok": (
        "Вы сотрудник.\n"
        "Внизу: «Новый запрос», «Мои заявки», «Собранные цены», «Помощь».\n"
        "Нажмите «Новый запрос», выберите беседу и напишите товар."
    ),
    "employee_ask_prompt": "Напишите товар и характеристики одним сообщением.",
    "employee_ask_pick_group": "В какую беседу отправить запрос?",
    "employee_no_client_group": (
        "Нет клиентской беседы. Попросите владельца привязать её в меню."
    ),
    "employee_requests_list": "Ваши открытые заявки:",
    "employee_requests_empty": "Открытых заявок нет.",
    "employee_price_prompt": (
        "Заявка #{request_id}. Напишите цену.\n"
        "Если поставщиков несколько: номер поставщика и цена, например 3 85000."
    ),
    "supplier_start_ok": (
        "Здравствуйте! Вы подключены как поставщик.\n"
        "Отвечайте reply на сообщение с номером заявки (#N)."
    ),
    "deal_need_args": (
        "Укажите заявку, поставщика и цену.\n"
        "Пример: «беру #12 у поставщика 3 за 85000»\n"
        "Или: /deal 12 3 85000"
    ),
    "alert_morning_price_empty": (
        "[ALERT] Утренний прайс не собран — черновика нет.\n"
        "Причины:\n{reason_block}\n"
        "Диагностика: «Меню» → «Прайс» → «Парсер»."
    ),
    "alert_regex_fallback": "{reason_block}",
    "alert_lookup_miss": (
        "[ALERT] Цена из утверждённого прайса не найдена.\n"
        "{reason_block}\n"
        "Сотруднику отправлена сводка промахов с кнопкой «Найти цену в прайсе»."
    ),
    "alert_morning_price_partial": (
        "[ALERT] Часть товаров выпала из черновика прайса.\n"
        "{reason_block}\n"
        "Черновик создан без них — проверьте наценки для пропавших моделей."
    ),
    "price_changed_digest": (
        "Изменения в прайс-каналах за {date}:\n{lines_block}\n"
        "Черновик не создавался — нажмите «Обновить прайс» или запустите сбор вручную."
    ),
    "price_changed_digest_line": "• {title} — {price} ₽ ({change})",
    "price_rebuild_started": "Сбор прайса запущен — черновик придёт отдельным сообщением.",
    "help": (
        "Кнопки внизу, личка с ботом.\n"
        "1. «Новый запрос» — беседа, затем товар одним сообщением.\n"
        "2. «Мои заявки» — карточка: перепроверка, торг, сделка, отмена.\n"
        "3. «Неразобранные ответы» — ответы поставщиков без заявки.\n"
        "4. «Помощь» — эта памятка.\n"
        "Владелец: «Меню», «Заявки», «Отчёт за день», «Закупки», «Наценки».\n"
        "«Отмена» на шаге ввода возвращает в меню. Нет кнопок — /start."
    ),
    "help_rfq_off": (
        "Кнопки внизу, личка с ботом. Цена берётся из утверждённого прайса.\n"
        "1. «Новый запрос» — беседа, затем товар одним сообщением.\n"
        "2. «Мои заявки» — «Проверить парсер», «Найти цену в прайсе», «Сделка».\n"
        "3. «Сделка» показывает закуп и кнопку «Зафиксировать». Другую цену можно вписать.\n"
        "4. «Собранные цены» и «Помощь».\n"
        "Владелец: «Меню», «Заявки», «Отчёт за день», «Закупки», «Наценки».\n"
        "«Отмена» на шаге ввода возвращает в меню. Нет кнопок — /start."
    ),
    "unknown_command": "Такой команды нет.",
    "button_stale": "Кнопка устарела, откройте меню.",
    "cancel_confirm": "Отменить заявку #{request_id}?",
    "close_confirm": "Закрыть заявку #{request_id}?",
    "deal_confirm_prompt": (
        "Заявка #{request_id}.\n"
        "{price_block}\n"
        "Зафиксировать сделку по закупу или вписать другую?"
    ),
    # Owner admin menu
    "admin_main_menu": (
        "Сейчас: заявки, новые чаты, прайс.\n"
        "Реже: отчёты, люди, настройки."
    ),
    "admin_requests_list": "Заявки (новые сверху):",
    "admin_requests_empty": "Заявок пока нет.",
    "admin_request_detail": (
        "Заявка #{request_id}\n"
        "Статус: {status_label}\n"
        "Текст: {source_text}\n"
        "{quotes_block}"
    ),
    "admin_request_purge_confirm": (
        "Удалить заявку #{request_id} навсегда? Сообщения и котировки тоже удалятся."
    ),
    "admin_request_already_done": (
        "Заявка #{request_id} уже закрыта или отменена."
    ),
    "admin_supplier_list": "Список поставщиков:",
    "admin_supplier_detail": (
        "Поставщик #{supplier_id} {supplier_name}\n"
        "Активен: {active}\n"
        "RFQ включён: {rfq_enabled}\n"
        "Telegram ID: {telegram_id}\n"
        "ЛС открыт (dm_ok): {dm_ok}\n"
        "Канал прайса: {price_channel_label}\n"
        "Бот прайса: {bot_label}\n"
        "Категории заявок: {categories_label}"
    ),
    "admin_supplier_detail_channel_only": (
        "Поставщик #{supplier_id} {supplier_name}\n"
        "Активен: {active}\n"
        "Канал прайса: {price_channel_label}\n"
        "Категории заявок: {categories_label}\n"
        "Цены берутся только из канала прайса — личка и RFQ не используются."
    ),
    "admin_supplier_categories": (
        "Категории поставщика #{supplier_id} {supplier_name}\n\n"
        "Заявка уходит только по включённым категориям.\n"
        "Нажмите строку, чтобы включить или выключить."
    ),
    "admin_supplier_channel_pick": (
        "Выберите канал прайса для поставщика #{supplier_id}:\n"
        "⏳ — канал ещё не готов"
    ),
    "admin_channel_not_ready": (
        "Канал ещё не готов, подождите ✅\n"
        "Telegram ID канала появится после первой синхронизации парсера."
    ),
    "admin_channel_taken": (
        "Этот канал уже привязан к другому поставщику. "
        "Сначала отвяжите его там или выберите другой канал."
    ),
    "admin_channel_bound": (
        "Канал {channel_label} привязан к поставщику #{supplier_id}."
    ),
    "admin_channel_unbound": "Канал прайса отвязан от поставщика #{supplier_id}.",
    "admin_supplier_bind_prompt": (
        "Как привязать личный Telegram поставщика?\n"
        "↩️ Переслать сообщение — бот сам увидит ID\n"
        "🔗 Ссылка — поставщик откроет ссылку и нажмёт Start\n"
        "⏭ Пропустить — работа только через групповой чат"
    ),
    "admin_supplier_forward_prompt": (
        "Перешлите боту любое сообщение от поставщика. "
        "Если в настройках приватности ID скрыт, используйте ссылку."
    ),
    "admin_supplier_bind_link": (
        "Отправьте поставщику одноразовую ссылку:\n{link}\n\n"
        "После нажатия Start личка откроется автоматически."
    ),
    "admin_bind_link_unavailable": (
        "Ссылка временно недоступна: у бота не задан username в настройках.\n"
        "Используйте «Переслать сообщение» или добавьте username бота позже."
    ),
    "admin_supplier_forward_hidden": (
        "Не удалось определить ID отправителя — настройки приватности скрывают его.\n"
        "Создайте поставщику одноразовую ссылку кнопкой ниже."
    ),
    "admin_supplier_invalid_telegram_id": (
        "Не распознал ID. Перешлите сообщение от поставщика или попробуйте ссылку."
    ),
    "admin_supplier_telegram_id_busy": (
        "Этот Telegram ID уже занят другим поставщиком, сотрудником или владельцем. "
        "Попробуйте ссылку, если человек тот же."
    ),
    "admin_supplier_bound": (
        "Поставщик #{supplier_id} {supplier_name} привязан к Telegram ID {telegram_id}.\n"
        "Личные сообщения открыты."
    ),
    "admin_supplier_unbound": (
        "Личка отвязана от поставщика #{supplier_id} {supplier_name}.\n"
        "Групповой чат остаётся активным."
    ),
    "admin_bind_conflict_notice": (
        "Внимание: поставщик #{supplier_id} {supplier_name} пытался привязать "
        "Telegram ID {telegram_id}, но оно уже занято другим пользователем. "
        "Создайте новую ссылку, если нужно."
    ),
    "supplier_bind_conflict": (
        "Этот Telegram-аккаунт уже привязан к другому пользователю бота. "
        "Попросите заказчика отправить вам новую ссылку."
    ),
    "supplier_bind_token_invalid": (
        "Ссылка недействительна, уже использована или устарела. "
        "Попросите заказчика прислать новую."
    ),
    # Legacy templates kept for backwards compatibility with old admin callbacks
    "admin_supplier_tgid_prompt": (
        "Отправьте Telegram ID поставщика (только цифры из @userinfobot)\n"
        "или перешлите любое сообщение от этого человека."
    ),
    "admin_supplier_tgid_saved": (
        "Telegram ID {telegram_id} сохранён для поставщика #{supplier_id}.\n"
        "Поставщику нужно написать боту /start в ЛС, чтобы открыть личные сообщения."
    ),
    "admin_supplier_tgid_taken": (
        "Telegram ID {telegram_id} уже используется другим поставщиком или чатом. "
        "Введите другой ID."
    ),
    "admin_supplier_tgid_cleared": (
        "Telegram ID сброшен для поставщика #{supplier_id}.\n"
        "RFQ в личку не пойдёт, пока ID не задан снова и поставщик не нажмёт /start."
    ),
    "admin_supplier_chats": "Чаты поставщика #{supplier_id} (всего {count}):",
    "admin_client_groups": "Клиентские беседы:",
    "admin_pending_chats": "Новые чаты, куда добавили бота:",
    "admin_bind_supplier": "Выберите поставщика для этой беседы:",
    "admin_price_channels": "Каналы прайсов поставщиков:\n{channels_block}",
    "admin_price_channels_error": "Не удалось загрузить каналы: {detail}",
    "admin_price_channels_unbound_hint": (
        "⚠️ Непривязанных каналов: {count}. Их цены не участвуют в прайсе — "
        "нажмите «Привязать»."
    ),
    "admin_price_channel_bind": (
        "Выберите поставщика для канала прайса:\n"
        "Привязка = обнуляет курсор синхронизации, канал заберётся заново."
    ),
    "admin_parser_screen": (
        "🔍 Парсер — {tab_title}\n\n{body_block}\n\n{meta_block}"
    ),
    "admin_parser_run_started": (
        "Запущено. Забираю {posts} последних сообщения каждого канала, "
        "потом собираю {how}."
    ),
    "admin_parser_error": (
        "🔍 Парсер недоступен: {detail}\n"
        "Проверь PARSER_API_URL (порт 8000) и PARSER_API_TOKEN = API_AUTH_TOKEN парсера."
    ),
    "admin_bot_sources": "Боты поставщиков:\n{body_block}\n\n{meta_block}",
    "admin_bot_sources_error": "Не удалось прочитать ботов поставщиков: {detail}",
    "admin_await_bot_handle": (
        "Введите @username бота поставщика.\n"
        "Автоматических сообщений и кликов их боту не отправляем."
    ),
    "admin_bot_not_ready": (
        "Источник ещё нельзя включить: {reason}\n"
        "Нужны поставщик, паспорт ленты и проверка, что это бот или личный диалог."
    ),
    "admin_bot_peer_pending": (
        "Парсер ещё не проверил, что это бот.\n"
        "На процессе tg-runtime включите SUPPLIER_BOT_FEED_ENABLED=true.\n"
        "Подождите несколько секунд и нажмите «Включить» снова."
    ),
    "admin_bot_bound": "Бот {label} привязан к поставщику #{supplier_id} и включён.",
    "admin_bot_taken": "Этот бот уже привязан к другому поставщику.",
    "admin_bot_unbound": "Бот отвязан. Пассивный сбор этого источника выключен.",
    "admin_bot_deleted": "Бот удалён. Сбор этой ленты остановлен.",
    "admin_bot_supplier_changed": "Поставщик бота {label}: #{supplier_id}.",
    "admin_bot_passport_saved": "Паспорт ленты записан: окно вокруг 11:00, старше 8 часов не берём.",
    "admin_bot_paused": "Ленты ботов поставщиков на паузе: {count}.",
    "admin_bot_feed_state": (
        "Источник {source_key}\n"
        "Частей: {parts}\n"
        "Возраст: {age}\n"
        "Полнота: {completeness}\n"
        "Свежесть: {freshness}\n"
        "Бизнес: {business}\n"
        "Ошибка клика: {click_error}"
    ),
    "admin_bot_buttons_screen": (
        "Кнопки их бота {source_key}, сообщение от {message_at}\n"
        "{body_block}\n"
        "{transport_note}"
    ),
    "admin_bot_collect_started": "Сбор по кнопке запущен. Клик делает парсер, не этот бот.",
    "admin_bot_collect_result": "Собрано позиций: {items}. Черновик: {draft}.",
    "admin_bot_collect_denied": "Клик не выполнен: {reason}",
    "admin_bot_run_started": (
        "Сбор лент ботов запущен. Утренний прайс каналов эта кнопка не трогает."
    ),
    "admin_business_window_expired": (
        "Окно ответа в этом чате истекло (около 24 часов без входящего). Повтора нет."
    ),
    "admin_await_supplier_name": "Введите название нового поставщика:",
    "admin_await_rename": "Введите новое название поставщика:",
    "admin_await_channel_handle": (
        "Введите @username или ID канала с прайсами:\n"
        "Пример: @supplier_prices или -1001234567890\n"
        "Числовой ID — полный, в формате -100… (как в Telegram Bot API)."
    ),
    "admin_need_name": "Название не может быть пустым. Введите ещё раз:",
    "admin_need_channel": "Канал не может быть пустым. Введите ещё раз:",
    "admin_channel_added": (
        "Канал {label} добавлен. Статус: {status_label}.\n"
        "Чтобы прайсы читались, откройте карточку поставщика и нажмите «Канал прайса»."
    ),
    "admin_channel_add_error": "Не удалось добавить канал: {detail}",
    "admin_channel_add_duplicate": (
        "Такой канал уже добавлен. Дождитесь статуса ✅ или удалите старую запись."
    ),
    "admin_channel_add_unavailable": (
        "Сервис парсера каналов недоступен. "
        "Проверьте, что tg-parser-api запущен и PARSER_API_URL/PARSER_API_TOKEN заданы."
    ),
    "admin_price_channel_delete_error": (
        "Не удалось удалить канал. Проверьте доступность сервиса парсера."
    ),
    "admin_publish_channels": (
        "Каналы публикации прайса (✅ — прайс уходит туда):\n{channels_block}"
    ),
    "admin_await_publish_channel": (
        "Введите @username или числовой ID канала:\n"
        "Пример: @price_channel или -1001234567890\n"
        "Прайс опубликует аккаунт парсера. Он должен быть администратором с правом писать."
    ),
    "admin_publish_channel_added": "Канал {label} добавлен в публикацию.",
    "admin_publish_channel_error": "Не удалось добавить канал: {detail}",
    "admin_publish_channel_removed": "Канал {label} удалён из публикации.",
    "admin_publish_channel_missing": "Такого канала в списке уже нет.",
    "admin_price_channel_restored": (
        "Канал {label} восстанавливается. Дождитесь статуса ✅ в списке каналов."
    ),
    "admin_price_channel_restore_error": (
        "Не удалось восстановить канал. Проверьте доступность сервиса парсера "
        "или добавьте канал заново через «➕ Добавить канал»."
    ),
    "admin_price_channel_unbound": (
        "Канал удалён. Снята привязка у поставщиков: {count}."
    ),
    "admin_employees_list": "Список сотрудников:",
    "admin_employee_detail": (
        "Сотрудник #{employee_id} {employee_name}\n"
        "Telegram ID: {telegram_id}\n"
        "Активен: {active}"
    ),
    "admin_await_employee_name": "Введите имя нового сотрудника:",
    "admin_await_employee_telegram_id": (
        "Отправьте Telegram ID сотрудника (только цифры из @userinfobot)\n"
        "или перешлите любое сообщение от этого человека."
    ),
    "admin_employee_need_name": "Имя не может быть пустым. Введите ещё раз:",
    "admin_employee_invalid_telegram_id": (
        "Некорректный Telegram ID. Введите только цифры из @userinfobot "
        "или перешлите сообщение сотрудника."
    ),
    "admin_employee_duplicate_telegram_id": (
        "Сотрудник с Telegram ID {telegram_id} уже есть в базе. "
        "Введите другой ID или отмените добавление."
    ),
    "admin_employee_forward_hidden": (
        "Не удалось определить ID отправителя (скрыт настройками приватности). "
        "Пришлите числовой ID из @userinfobot."
    ),
    "admin_employee_delete_confirm": (
        "Удалить сотрудника #{employee_id} {employee_name}?"
    ),
    "admin_employee_deleted": "Сотрудник #{employee_id} удалён.",
    "admin_employee_has_requests": (
        "Нельзя удалить сотрудника #{employee_id}: на нём {count} заявок. "
        "Сначала удалите заявки в разделе «Заявки»."
    ),
    "admin_supplier_delete_confirm": (
        "Удалить поставщика #{supplier_id} {supplier_name}? "
        "Его чаты, котировки и прайсы тоже удалятся."
    ),
    "admin_supplier_deleted": "Поставщик #{supplier_id} удалён.",
    "admin_dialog_expired": "Сессия устарела. Начните сначала через /menu.",
    "admin_unknown_command": "Неизвестная команда. Используйте /menu",
    "admin_error": "Ошибка: {detail}",
    "llm_billing_reminder": (
        "Напоминание: пополните баланс {provider}.\n"
        "Ориентировочная стоимость: {price_text}.\n"
        "Оплата: {payment_url}"
    ),
    "llm_price_updated": "Цена LLM обновлена:\n{price_text}",
    "llm_price_usage": "Использование: /set_llm_price <текст цены>\nТекущая: {price_text}",
    "admin_chat_added": "Беседа добавлена как «{role}». Можно поменять в /menu → Новые чаты.",
    "admin_chat_conflict": "Чат уже привязан как {role}. Сначала отвяжите в /menu.",
    "admin_chat_bot_removed": "Бота удалили из беседы {chat_id}. Она деактивирована.",
    "admin_chat_classify_prompt": (
        "Бота добавили в беседу «{title}».\n"
        "Как её использовать?"
    ),
}


_SUPPLIER_LABEL_TEMPLATES = frozenset(
    {
        "deal_closed",
        "setprice_ok",
        "bargain_sent",
        "alert_unbound_supplier_message",
        "alert_auto_bound_supplier_price",
        "supplier_quote_staff",
        "supplier_below_channel_price",
        "supplier_low_confidence_staff",
        "price_changed_staff",
    }
)


def format_supplier_label(name: str | None, supplier_id: int | None) -> str:
    """Format the unified supplier label: ``{name} (#{id})``, ``#{id}`` or ``—``."""
    if name and supplier_id is not None:
        return f"{name} (#{supplier_id})"
    if supplier_id is not None:
        return f"#{supplier_id}"
    return "—"


def _format_field(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _format_available(value: Any) -> str:
    if value is True:
        return "есть"
    if value is False:
        return "нет"
    return "—"


def _format_price(value: Any) -> str:
    if value is None:
        return "—"
    return f"{value} ₽"


def _format_client_price(value: Any) -> str:
    """Client-facing price: whole rubles without a trailing «.00»."""
    if value is None:
        return "—"
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    text = format(amount, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text} ₽"


def _format_qty(value: Any) -> str:
    if value is None:
        return "—"
    return str(value)


def render_template(name: str, **kwargs: Any) -> str:
    """Render a named template with safe defaults for optional SKU fields."""
    if name not in TEMPLATES:
        raise KeyError(f"Unknown template: {name}")

    kwargs.pop("normalized_json", None)
    if name in _SUPPLIER_LABEL_TEMPLATES:
        supplier_name = kwargs.pop("supplier_name", None)
        supplier_id = kwargs.pop("supplier_id")
        kwargs["supplier_label"] = format_supplier_label(supplier_name, supplier_id)

    if name == "ask":
        kwargs.setdefault("request_id", kwargs.get("request_id", ""))
        kwargs.setdefault("source_text", (kwargs.get("source_text") or "").strip())

    if name == "supplier_quote_parsed":
        kwargs.pop("available", None)
        kwargs.pop("qty", None)
        kwargs.pop("request_id", None)
        kwargs.setdefault("price_text", _format_client_price(kwargs.pop("price", None)))

    if name == "supplier_quote_staff":
        kwargs.pop("available", None)
        kwargs.pop("qty", None)
        kwargs.setdefault(
            "purchase_price_text", _format_price(kwargs.pop("purchase_price", None))
        )
        kwargs.setdefault("price_text", _format_price(kwargs.pop("price", None)))

    if name == "supplier_below_channel_price":
        kwargs.setdefault("price_text", _format_price(kwargs.pop("price", None)))

    if name == "client_price_updated":
        kwargs.setdefault("price_text", _format_price(kwargs.pop("price", None)))
    if name == "cheaper_published_staff":
        kwargs.setdefault("price_text", _format_price(kwargs.pop("price", None)))

    if name == "channel_price_offer":
        kwargs.setdefault("price_text", _format_price(kwargs.pop("price", None)))
        kwargs.setdefault("sku_text", "—")

    if name == "status_summary":
        kwargs.setdefault("quotes_block", kwargs.get("quotes_block") or "—")
        kwargs.setdefault("deal_block", kwargs.get("deal_block") or "")

    if name == "price_draft":
        kwargs.setdefault("items_block", kwargs.get("items_block") or "—")

    if name == "price_list_published_html":
        kwargs["groups_block"] = kwargs.get("groups_block") or "—"
        kwargs.setdefault("date", "—")

    if name == "supplier_delivery_failed":
        kwargs.setdefault("failed_block", kwargs.get("failed_block") or "—")
        kwargs.setdefault("kind", kwargs.get("kind") or "ask")

    if name == "admin_business_status":
        kwargs.setdefault("connections_block", kwargs.get("connections_block") or "нет")
        kwargs.setdefault("suppliers_block", kwargs.get("suppliers_block") or "нет")

    if name == "admin_price_channels":
        kwargs.setdefault("channels_block", "Список пуст.")

    if name == "admin_publish_channels":
        kwargs.setdefault("channels_block", "Список пуст.")

    if name == "admin_parser_screen":
        kwargs.setdefault("body_block", "—")
        kwargs.setdefault("meta_block", "")

    if name == "admin_bot_buttons_screen":
        kwargs.setdefault("body_block", "Кнопок нет.")
        kwargs.setdefault("transport_note", "")
        kwargs.setdefault("message_at", "—")

    if name == "markup_new_product_prompt":
        kwargs.setdefault("rule_label", "товар")

    if name == "admin_price_channel_unbound":
        kwargs.setdefault("count", 0)

    if name == "admin_supplier_detail":
        kwargs.setdefault("telegram_id", "—")
        kwargs.setdefault("dm_ok", "—")
        kwargs.setdefault("price_channel_label", "не привязан")
        kwargs.setdefault("bot_label", "не привязан")
        kwargs.setdefault("categories_label", "—")

    if name == "admin_supplier_detail_channel_only":
        kwargs.setdefault("price_channel_label", "не привязан")
        kwargs.setdefault("categories_label", "—")

    return TEMPLATES[name].format(**kwargs)


COMMAND_USAGE: dict[str, str] = {
    "ask": "Товар пишите обычным сообщением после кнопки «Новый запрос» (или /ask <товар>).",
    "deal": (
        "Формат: /deal <id заявки> <цена> — сделка по цене из прайса; "
        "либо /deal <id> <id поставщика> <цена>."
    ),
    "setprice": "Формат: /setprice <id заявки> <id поставщика> <цена> [кол-во].",
    "status": "Формат: /status <id заявки>.",
    "cancel": "Формат: /cancel <id заявки>.",
    "approve_price": "Формат: /approve_price <id черновика> или /reject_price <id черновика>.",
}


def render_invalid_command(command: str | None = None) -> str:
    usage = COMMAND_USAGE.get(command or "")
    if usage:
        return render_template("invalid_command_with_usage", usage=usage)
    return render_template("invalid_command")
