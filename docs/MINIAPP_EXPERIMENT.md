# Telegram Mini App CRM — эксперимент, не основной продукт

> **Статус: проверка теории.** Это не второй продукт и не замена клавиатуре бота.
> Никаких коммитов, пушей и деплоев из этой работы не делалось; в боевом контуре
> мини-апп не включён (`MINIAPP_ENABLED=false` по умолчанию). Всё новое удаляется
> списком файлов из раздела «Реестр файлов» — одной командой на снос плюс девять
> однострочных ревертов.

## 1. Что проверялось

Можно ли дать сотруднику и владельцу экран поверх **тех же** сервисов, что уже
обслуживают Telegram-бота, не копируя бизнес-правила. Критерий проверки: если
правило меняется в боте, экран меняется сам, потому что своей реализации у него
нет. Ни одного решения о деньгах, о лучшей цене или о сделке во фронтенде и в
маршрутах мини-аппа не принимается — маршрут только вызывает ту же функцию, которую
вызывает хендлер бота.

## 2. Границы (что специально НЕ делалось)

- `tg-channel-parser/` не тронут: обращение только через существующий
  `app/services/parser_client.py` по `PARSER_API_URL`. Никакого MTProto/Pyrogram в backend.
- Второй базы, второго порта и второго процесса нет: статику раздаёт тот же FastAPI.
- Пользовательского юзербота для чтения переписки покупателя нет; Telegram Business
  остаётся в существующем вебхуке.
- Второго пути публикации цены нет: мини-апп вызывает
  `publish_price_list_price_safe` / `first_price_publication_service`, а не кладёт
  сообщение в outbox сам.
- `purge`, переключение LLM-провайдера и креды парсера на экран не вынесены.
- Свободный текст поставщику отсутствует как класс: поставочные действия — только
  шаблонные флоу бота. В клиентскую группу текст пишет бот, с аудитом и идемпотентностью.

## 3. Авторизация

- Единственный источник личности — `Telegram.WebApp.initData`, строкой из тела
  `POST /miniapp/session` (или заголовка `X-Telegram-Init-Data`). `initDataUnsafe`
  не читается нигде.
- Проверка — HMAC по спецификации <https://core.telegram.org/bots/webapps>:
  `secret_key = HMAC_SHA256(key=b"WebAppData", msg=bot_token)`,
  `hash = HMAC_SHA256(secret_key, check_string)`, где `check_string` — отсортированные
  по ключу строки `key=value` без `hash`. Порядок вывода ключей зафиксирован тестом
  `test_secret_key_derivation_order`: обратный порядок выглядит правдоподобно и
  падает на каждом реальном клиенте.
- Отказ: нет `hash`/`auth_date`, `auth_date` старше 24 ч или в будущем > 60 с,
  длина > 8 КБ, подпись не совпала, неизвестный Telegram id, неактивный сотрудник.
- Сессия — подписанный HMAC-токен в cookie `miniapp_session`: `HttpOnly`,
  `SameSite=Strict`, `Path=/miniapp`, `Max-Age=12h`, `Secure` из настроек. Таблицы
  сессий нет, роль в cookie нет.
- Роль пересобирается **на каждый запрос** (`owner` → активный `employee` → 403),
  поэтому деактивация сотрудника отрезает доступ сразу, даже с валидным cookie.
- В лог пишутся `tg_id` и действие. `initData`, токен бота и `hash` — никогда.
- Секреты вебхука (`X-Telegram-Bot-Api-Secret-Token`) и `/jobs/*` не изменены.
- 403 всегда содержит одну русскую фразу: «Доступ к мини-приложению только для
  сотрудников сервиса.»

## 4. Флаги и dark launch

| Настройка | По умолчанию | Значение |
|---|---|---|
| `MINIAPP_ENABLED` | `false` | false = все `/miniapp/*` отвечают 403, хук транскрипта в вебхуке — no-op |
| `MINIAPP_URL` | пусто | публичный HTTPS-адрес; пусто — `setChatMenuButton` не вызывается |
| `MINIAPP_COOKIE_SECURE` | `true` | `false` только для локального http-превью |

`SUPPLIER_RFQ_ENABLED` читается сервером **на каждой сессии**: при `false` из меню
пропадают «Торг», «Перепроверить», «Неразобранные ответы», привязка поставщика и
экран Business, а соответствующие маршруты отдают 403 (`Depends(require_rfq)`).
Во фронтенде флага нет — список экранов приходит из `/miniapp/session`.

## 5. Маршруты и чужие сервисы

Все HTTP-маршруты — в `backend/app/miniapp/routes/`, каждый дергает существующий
сервис. Ключевые соответствия (полный список — `GET /openapi.json`, 43 пути с
префиксом `/miniapp` из 55 в приложении):

| Маршрут | Вызываемая функция бота |
|---|---|
| `POST /session`, `GET /me` | `auth.verify_init_data` + `principal.resolve_principal` + `get_settings()` |
| `GET /requests?scope=own\|all` | `request_service.list_open_requests_for_employee` / `admin_service.list_requests` |
| `GET /requests/{id}` | `load_request_for_employee` + `request_card_service.render_request_card` |
| `POST /requests` | `batch_request_service.should_use_batch_flow` → `create_draft_batch`, иначе `request_service.create_request` |
| `POST /requests/{id}/setprice` | `quote_service.upsert_quote(source=manual, confidence=1.0)` |
| `POST /requests/{id}/deal` | `deal_service.create_deal` / `create_deal_from_selection` |
| `POST /requests/{id}/cancel` | `deal_service.cancel_request` |
| `POST /requests/{id}/lookup` | `publish_price_list_price_safe` + `price_service.lookup_approved_price_list` + `record_lookup_misses` |
| `POST /requests/{id}/cheaper` | `employee_commands._run_cheaper` |
| `POST /requests/{id}/bargain` `[RFQ]` | `bargain_service.start_bargain` (текст — только `TEMPLATES`) |
| `POST /requests/{id}/recheck` `[RFQ]` | `recheck_service.schedule_recheck` |
| `GET /pending-items`, `…/bind`, `…/ignore` `[RFQ]` | `supplier_review_service` + `application.manual_bind.manual_bind_message` |
| `GET|POST /conversations…` | `client_transcript_service` + `admin_service.list_client_groups` |
| `GET|POST /price/channels`, `/price/parser-status` | `parser_client` (ответ зачищается `scrub_secrets`) |
| `GET|POST /price/publish-channels` | `publish_channel_service` |
| `POST /price/morning-price` | `jobs_router._run_locked(session, "morning-price", run_morning_price)` — тот же advisory lock, что у крона |
| `GET /price/supplier-bots` | `parser_client.list_bot_sources` (только чтение) |
| `GET /reports/{day\|week}`, `/reports/purchases` | `report_service.build_report` / `purchase_report_service` |
| `GET /dead-letters`, `…/replay`, `…/close` | `dlq_service` |
| `POST /menu-button` | `TelegramClient.set_chat_menu_button`, только при заданном `MINIAPP_URL` |

Деньги во всех ответах — десятичные **строки** (`serialize.money`); число в теле
денежного поля даёт 422, потому что pydantic v2 не приводит `int` к `str`.

## 6. Единственные два extracted-правила

Чтобы экран не стал копией правил, из `handlers/employee_home.py` вынесены:

1. `request_service.list_open_requests_for_employee` + константа `OPEN_REQUEST_STATUSES`
   (раньше — приватный кортеж `_OPEN` в хендлере).
2. `price_actor_service.resolve_manual_price_supplier` — «поставщик для ручной цены:
   единственная котировка → иначе `selected_supplier_id` опубликованного выбора».

Хендлер вызывает обе функции сам, вывод побайтово прежний. Эти два рефактора можно
оставить в репозитории даже после сноса мини-аппа.

## 7. Транскрипт клиентских бесед

Новая таблица `client_group_messages` (миграция `0037_client_group_messages`,
head: `0037`) — потому что в `messages_in`/`messages_out` `supplier_id`
`nullable=False`, а клиентская группа к ним не привязывается.

- Поля: `chat_id`, `client_group_id`, `direction` (`inbound`/`outbound`), `tg_message_id`,
  `from_telegram_id`, `actor_telegram_id`, `dedupe_key`, `text`, `sent_at`.
  «Доставлено» на экране — это `tg_message_id IS NOT NULL`, отдельного статуса нет.
- Индексы: частичный unique `(chat_id, tg_message_id) WHERE tg_message_id IS NOT NULL`,
  частичный unique `dedupe_key WHERE dedupe_key IS NOT NULL`, `(chat_id, id)` для ленты.
- Исходящий ответ: INSERT по `dedupe_key` → `telegram.send_message` (бот,
  существующий клиент) → простановка `tg_message_id`/`send_status` →
  `audit_service.record_admin_mutation(action="miniapp_client_reply")`.
- Хук вебхука — одна строка в `webhook_router._route_message`, под `if
  get_settings().miniapp_enabled`, внутри `try/except` с `logger.warning`: падение
  транскрипта не может сломать обработку сообщения.
- Сотрудник видит только те группы, где у него были заявки; владелец — все.

## 8. Экраны

Мобильный — одна колонка и нижняя навигация; ≥700 px — читаемая колонка 68ch;
≥1024 px — узкая боковая навигация 220px + контент. Цвета — `--tg-theme-*`, шрифт
системный, библиотек и картинок нет, первая загрузка — 39 КБ (HTML+CSS+JS, бюджет
80 КБ проверяется тестом `test_first_load_stays_under_budget`).

Сотрудник: Мои заявки, Новый запрос, Клиентские беседы (+ Неразобранные ответы при RFQ).
Владелец дополнительно: все заявки, Новые чаты (привязка), Прайс, Отчёты, Поставщики,
Сотрудники, Наценки, Ошибки системы (+ Business при RFQ).

Пусто / загрузка / ошибка — по одной русской фразе; деструктивные действия — одно
подтверждение; после успеха показывается **тот же текст**, что прислал бы бот.
Русских литералов в `app.js` нет: подписи приходят из `/session` (`labels.py`),
совпадение с клавиатурой бота проверяет `test_miniapp_labels_match_bot.py`.

## 9. Как посмотреть локально

```bash
# 1. включить экран и отключить Secure-флаг (http без TLS)
echo 'MINIAPP_ENABLED=true' >> .env
echo 'MINIAPP_COOKIE_SECURE=false' >> .env
# 2. миграция
uv run alembic upgrade head
# 3. процес
uv run uvicorn app.main:app --port 8000
# 4. ссылка-подпись локальным токеном из окружения
uv run python -m scripts.miniapp_dev_link --tg-id <telegram_id владельца>
```

Полученную ссылку открыть в браузере. Ссылка сама по себе credential: даёт доступ
под этим id на время окна `auth_date`, в чаты и логи её не кладут.

Варианты интерфейса проверяются двумя процессами на одной песочнице:
`SUPPLIER_RFQ_ENABLED=false` — как в бою по умолчанию (без «Торга», «Перепроверить»,
«Неразобранных ответов» и Business), `SUPPLIER_RFQ_ENABLED=true` — наследованный RFQ-флоу,
где эти экраны и кнопки появляются. Разница только в этом флаге: меню и действия
сервер отдаёт из него, фронтенд ничего не угадывает.

## 10. Что остаётся сделать человеку (для боевого включения)

1. **BotFather / Telegram**: у бота должен быть HTTPS-домен; для кнопки меню —
   Bot Settings → Menu Button → `MINIAPP_URL`, либо `POST /miniapp/menu-button`
   из уже открытого экрана (владелец) — это и есть вызов `setChatMenuButton`.
2. **Coolify**: в env существующего backend-ресурса добавить `MINIAPP_ENABLED`,
   `MINIAPP_URL`, `MINIAPP_COOKIE_SECURE` и перекатать ресурс. Отдельного деплоя нет.
3. **nginx**: блок `location /miniapp` (образец — `deploy/nginx.conf.example`),
   обязательны `Host` и `X-Forwarded-Proto`.
4. **Группы клиентов**: добавить бота админом в каждую группу или выключить
   Privacy Mode и пересоздать бота в группе — иначе входящие сообщения не долетают
   и транскрипт остаётся пустым.

## 11. Тесты

```bash
# мини-апп целиком
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u NODE_USE_ENV_PROXY \
  PYTHONIOENCODING=utf-8 uv run pytest tests/test_miniapp_*.py -q

# затронутые хендлеры (экстракции + вебхук + сделки)
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u NODE_USE_ENV_PROXY \
  PYTHONIOENCODING=utf-8 uv run pytest tests/test_webhook_ask.py tests/test_admin_menu.py \
  tests/test_deal_service.py tests/test_messages_unique.py tests/test_migration_head_contract.py \
  tests/test_bargain_command.py tests/test_bargain_service.py tests/test_bargain_reply_price_bargain.py -q

# полный прогон против живой PostgreSQL (нужен CREATE DATABASE)
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u NODE_USE_ENV_PROXY \
  PYTHONIOENCODING=utf-8 python -m pytest tests -q
```

Статический контур: `uv run ruff check app tests`,
`uv run mypy app --config-file pyproject.toml`.

Результаты прогона — в конце этого файла, раздел «Итог проверки».

## 12. Реестр файлов

### Новые (удаляются сном каталогов/файлов)

```
backend/app/miniapp/                      # весь каталог
  __init__.py router.py config_gate.py auth.py principal.py deps.py
  schemas.py serialize.py errors.py labels.py readmodel.py static_routes.py
  routes/__init__.py routes/session.py routes/requests.py routes/conversations.py
  routes/inbox.py routes/admin.py routes/price.py routes/reports.py routes/dlq.py
  web/index.html web/app.js web/styles.css
backend/app/services/client_transcript_service.py
backend/app/services/price_actor_service.py        # экстракция, можно оставить
backend/app/migrations/versions/0037_client_group_messages.py
backend/scripts/miniapp_dev_link.py
backend/tests/miniapp_support.py
backend/tests/test_miniapp_auth.py
backend/tests/test_miniapp_money_is_string.py
backend/tests/test_miniapp_requests.py
backend/tests/test_miniapp_flags_rfq.py
backend/tests/test_miniapp_labels_match_bot.py
backend/tests/test_miniapp_serves_static.py
backend/tests/test_miniapp_transcript.py
backend/tests/test_miniapp_menus.py
backend/tests/test_miniapp_no_parser_credentials.py
backend/tests/test_miniapp_supplier_template_single_price.py
docs/MINIAPP_EXPERIMENT.md                         # этот файл
```

Одной командой (из корня репозитория):

```bash
rm -rf backend/app/miniapp backend/app/services/client_transcript_service.py \
  backend/app/services/price_actor_service.py \
  backend/app/migrations/versions/0037_client_group_messages.py \
  backend/scripts/miniapp_dev_link.py backend/tests/miniapp_support.py \
  backend/tests/test_miniapp_*.py docs/MINIAPP_EXPERIMENT.md
```

### Изменённые файлы и их реверт

| Файл | Строка | Что добавить/убрать при откате |
|---|---|---|
| `backend/app/main.py` | +2 | импорт `from app.miniapp.router import router as miniapp_router` и `app.include_router(miniapp_router)` |
| `backend/app/config.py` | +5 | `miniapp_enabled`, `miniapp_url`, `miniapp_cookie_secure` |
| `backend/app/db/models.py` | +45 | модель `ClientGroupMessage` (+ импорт в `__all__`, если был) |
| `backend/app/db/revision.py` | ±1 | `SCHEMA_REVISION = "0036_supplier_bot_inbox"` обратно |
| `backend/tests/test_migration_head_contract.py` | +3/−2 | expected head и позиция `0037` в цепочке |
| `backend/app/telegram/webhook_router.py` | +5 | хук `record_client_group_message` + импорт |
| `backend/app/handlers/employee_home.py` | +13/−47 | вернуть `_OPEN` и инлайн-выбор поставщика; либо оставить рефакторинг |
| `backend/app/services/request_service.py` | +28/−1 | `list_open_requests_for_employee` + `OPEN_REQUEST_STATUSES` |
| `backend/app/telegram/client.py` | +20 | метод `set_chat_menu_button` |
| `.env.example` | +9 | блок `MINIAPP_*` |
| `deploy/nginx.conf.example` | +10 | `location /miniapp` |
| `README.md` | +2/−1 | строка про `docs/MINIAPP_EXPERIMENT.md` и хед `0037` в списке миграций |
| `БЕЗОПАСНОСТЬ.md` | +18 | раздел «Мини-апп (эксперимент…)» |
| `Техническая документация  бот для закупок.md` | +26 | дерево `miniapp/`, DDL `client_group_messages`, абзац про `/miniapp/*`, `MINIAPP_*` в env, пункт 13 |
| `ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md` | +21/−1 | «Итерация мини-апп» + риск 21, хед в риске 18 |

Изначально итерация задумывалась без коммитов, но 2026-12-02 в 20:43 весь мини-апп попал
в коммит `b951b85` («fix: парсер переживает сбой задач, мини-апп остаётся выключенным»),
сделанный не в этой сессии. Коммит смешанный: рядом правки `tg-channel-parser` и
`docs/SUPPLIER_BOT_FEED_RUNBOOK.md`, поэтому `git revert b951b85` для сноса эксперимента
не подходит — он откатит и чужую работу.

Пути в таблице выше — это `git show --stat b951b85`, сверено с ним. Откат:

```bash
# 1. новые файлы — удалить
git rm -r backend/app/miniapp backend/scripts/miniapp_dev_link.py \
  backend/tests/miniapp_support.py backend/tests/test_miniapp_*.py \
  backend/app/migrations/versions/0037_client_group_messages.py docs/MINIAPP_EXPERIMENT.md
# 2. общие файлы — смотреть diff именно этого коммита и убирать его блоки вручную
git show b951b85 -- backend/app/main.py backend/app/config.py backend/app/db/models.py \
  backend/app/db/revision.py backend/app/telegram/webhook_router.py \
  backend/app/handlers/employee_home.py backend/app/services/request_service.py \
  backend/app/telegram/client.py .env.example deploy/nginx.conf.example README.md
```

Правки этой сессии поверх коммита (`labels.py`, `serialize.py`, `web/app.js`, `web/styles.css`,
`scripts/miniapp_dev_link.py`, этот файл и `ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md`) пока не закоммичены:
`git restore <файл>` возвращает их к состоянию `b951b85`.

После сноса обязательно `uv run alembic downgrade -1` (или `downgrade 0036`), иначе
БД останется с таблицей `client_group_messages` и ревизией `0037`, которых нет в коде.

## 13. Итог проверки

Прогон 2026-12-02, локальный PostgreSQL, `backend/`, флаг `MINIAPP_ENABLED` в тестах
включён только там, где это проверяется.

| Контур | Команда | Итог |
|---|---|---|
| Мини-апп целиком | `uv run pytest tests/test_miniapp_*.py -q` | **70 passed** за 47 с |
| Затронутые хендлеры | `uv run pytest tests/test_webhook_ask.py tests/test_admin_menu.py tests/test_deal_service.py tests/test_messages_unique.py tests/test_migration_head_contract.py tests/test_bargain_*.py -q` | **89 passed** за 75 с |
| Полный backend | `python -m pytest tests -q` | **12 failed, 932 passed, 4 skipped** за 11:45 |
| ruff | `uv run ruff check app tests` | 6 замечаний, ни одного в файлах мини-аппа |
| mypy | `uv run mypy app --config-file pyproject.toml` | 4 ошибки в `admin_menu.py`, проверено 169 файлов, `app/miniapp/` чист |

Состав 12 падений полного прогона совпадает с базлайном TEST-013 (`ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md`)
имена в имя: TEST-005/009 (8 падений Jev/binding/recheck), TEST-006
(`test_migration_0008`, Windows ProactorEventLoop), TEST-012 (`test_approver_confirm…`),
`test_channel_sku_price_projection::test_morning_price_hook_writes_only_under_flag` и
`test_supplier_reply_binding::test_matching_product_text_binds_without_confirm`.
Ни одного падения в `test_miniapp_*` — то есть регрессий у этой итерации нет.
Проходящих стало 859 → 932: +70 из них тесты мини-аппа, остальные — параллельная
итерация supplier-bot (коммиты `da4aad3…5818d1e`, к мини-аппу отношения не имеют).

Разбивка мини-апп-набора по файлам: auth 14, requests 12, money_is_string 8,
transcript 8, flags_rfq 6, labels_match_bot 6, menus 6, serves_static 5,
supplier_template_single_price 3, no_parser_credentials 2.

Что прогон не доказывает: живой Telegram-клиент (`send_message`, `setChatMenuButton`)
и внешний вид экрана в браузере/в клиенте не проверялись visually — это ручная проверка
после `MINIAPP_ENABLED=true` на стенде. Боевому боту из этой сессии ничего не отправлялось.

### 13.1 Что нашёл только прогон в браузере

Юнит-тесты покрывают HTTP и сериализацию, но не DOM: девять дефектов ниже всплыли
исключительно при кликах по живому экрану.

| Дефект | Чем оборачивался | Правка |
|---|---|---|
| `h()` вешал слушатель на событие `"Click"` вместо `"click"` | не работал ни один клик: навигация, кнопки действий, формы | `key.slice(2).toLowerCase()` в `web/app.js` |
| `window.prompt` / `window.confirm` (13 мест) | в Mini App нативных диалогов нет; в предпросмотре висящий диалог блокировал страницу и все кнопки оставались затемнёнными | `askText` / `askConfirm`: `showPopup` моста при настоящем initData, иначе полоса `.dialogwrap` на экране |
| Popup моста вызывался и в обычном браузере | `telegram-web-app.js` определяет `openPopup` вне Telegram, вызов молчит → кнопка снова мёртвая | ветка popup только при непустом `bridge.initData` |
| `boot()` при входе по cookie слал `POST /session` с пустым initData | 422 вместо экрана, на экране — сырой ключ `error` | повторный вход через `GET /me` (тот же `profile`), отказ по-прежнему формулирует сервер |
| Подписи грузились после отказа | текст «access_denied» ключом | отказ показывает Russian-detail ответа сервера |
| `scope=own` для владельца | 403 на первом экране | владелец по умолчанию «Все», чип «Мои» только при своём `employee_id` |
| `.push(cards)` вместо списка в «Новых чатах» | падение `appendChild` | `listOrEmpty(cards, …)` |
| Деньги и уверенность напрямую из API | `134300.00`, `0.9300000071525574` | `moneyOf()` (строка → «134 300 ₽»), `confOf()` (REAL → две цифры) |
| Отчёты и баннеры через `textContent` | сырой `<b>…</b>` из шаблонов бота | `botNodes()` — белый список `<b> <i> <u> <br>`, без `innerHTML` |

После правок: `uv run pytest tests/test_miniapp_*.py -q` — **70 passed за 56 с**
(в том числе `labels_match_bot`: каждый `U("…")`/`L("…")` из `app.js` существует на сервере —
поэтому для диалогов добавлены ключи `ok` и `dismiss` в `UI_TEXTS`), и `serves_static`
о том же бюджете: `app.js` 37.5 КБ + `styles.css` 7.0 КБ.

