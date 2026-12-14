# Telegram Mini App CRM — эксперимент, не основной продукт

> **Статус: проверка теории.** Это не второй продукт и не замена клавиатуре бота.
> Журнал клиента закоммичен (`b951b85`, `fc038b3`, `d333958`, `e3a3f66`); полиш
> 2026-12-05—06 (приклеенная голова, время в ленте, «Сводка дня» + `GET /stats`,
> `GET /labels`, чипы и завершение бесед) закоммичен 2026-12-06 одним коммитом вместе с
> `routes/stats.py`, `scripts/seed_demo_miniapp.py`,
> `tests/test_miniapp_{stats,labels_endpoint,close_conversation}.py` и миграцией
> `0041_client_group_closed_at`. Следующий срез (стеклянный UI `--glass-*`,
> `POST /conversations/{id}/ask`, шаг парсера в `create_request`, `staff_send.py`):
> см. разделы 5, 11 и реестр. Выкат — Coolify `bot-saller` (Dockerfile, ветка `main`),
> в боевом контуре включается только флагом `MINIAPP_ENABLED` (по умолчанию `false`).
> Откат: флаг в `false` + Restart (данные `/miniapp/*` → 403, хук транскрипта → no-op),
> затем Coolify Rollback на предыдущий образ, затем `git revert` коммита; миграции
> аддитивны и при выключенном флаге инертны, `downgrade` не обязателен. Всё новое
> удаляется списком файлов из раздела «Реестр файлов» — одной командой на снос плюс
> реверты блоков.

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
- Отказ формулирует сервер, фронтенд только печатает: `principal.DENIED` — это
  `render_template("miniapp_access_denied")` на всех проверках whitelist/роли,
  `render_template("rfq_disabled")` — на RFQ-маршрутах при выключенном флаге.
  Отдельная фраза `rfq_disabled` нужна, чтобы «Торг» не выглядел сломанной кнопкой.

## 4. Флаги и dark launch

| Настройка | По умолчанию | Значение |
|---|---|---|
| `MINIAPP_ENABLED` | `false` | false = все `/miniapp/*` отвечают 403, хук транскрипта в вебхуке — no-op |
| `MINIAPP_URL` | пусто | публичный HTTPS-адрес; пусто — новую кнопку через API не поставить |
| `MINIAPP_COOKIE_SECURE` | `true` | `false` только для локального http-превью |

**Кнопка «Мини-приложение» в Telegram** живёт на стороне Bot API: после
`POST /miniapp/menu-button` или ручного `setChatMenuButton` она **не исчезает** от
`MINIAPP_ENABLED=false`, пустого `MINIAPP_URL` и `git revert`. Спрятать:

1. Coolify: `MINIAPP_ENABLED=false`, `MINIAPP_URL` убрать или оставить пустым → Redeploy.
2. На сервере с `TELEGRAM_BOT_TOKEN` из `backend/`:  
   `uv run python -m scripts.clear_bot_menu_button`  
   (или `DELETE /miniapp/menu-button` от владельца, пока мини-апп ещё включён).
3. В клиенте Telegram закройте чат с ботом и откройте снова — иногда кэш меню обновляется
   только так.

`SUPPLIER_RFQ_ENABLED` читается сервером **на каждой сессии**: при `false` из меню
пропадают «Торг», «Перепроверить», «Неразобранные ответы», привязка поставщика и
экран Business, а соответствующие маршруты отдают 403 (`Depends(require_rfq)`).
Во фронтенде флага нет — список экранов приходит из `/miniapp/session`.

`/session` отдаёт девять флагов (`config_gate.feature_flags`):
`supplier_rfq_enabled`, `price_list_instant_answer_enabled`,
`auto_publish_first_valid_price`, `channel_sku_price_projection_enabled`,
`channel_price_offer_enabled`, `manual_price_use_markup`,
`supplier_bot_ingest_enabled`, `supplier_bot_business_channel_enabled`,
`miniapp_url_configured`.

Kill switch закрывает маршруты данных, но не статику: `/miniapp/`, `app.js`,
`styles.css` и `GET /labels` отвечают 200 и при `MINIAPP_ENABLED=false`, а неизвестный
путь отдаёт тот же `index.html` (SPA-фолбэк) — ссылка из меню не должна вести в 404.

## 5. Маршруты и чужие сервисы

Все HTTP-маршруты — в `backend/app/miniapp/routes/`, каждый дергает существующий
сервис. Ключевые соответствия (полный список — `GET /openapi.json`, он живёт только
при `DOCS_ENABLED=true`: 62 пути с префиксом `/miniapp` из 74 в приложении, 71 метод):

| Маршрут | Вызываемая функция бота |
|---|---|
| `POST /session`, `GET /me` | `auth.verify_init_data` + `principal.resolve_principal` + `get_settings()` |
| `GET /requests?scope=own\|all` | собственный inline-SQL (`routes/requests.py:162-205`): статус, поиск по тексту и номеру, клиентская цена из опубликованного выбора |
| `GET /requests/{id}` | `load_request_for_employee` + `request_card_service.render_request_card` |
| `POST /requests` | `batch_request_service.should_use_batch_flow` → `create_draft_batch`, иначе `request_service.create_request` |
| `POST /requests/{id}/setprice` | `quote_service.upsert_quote(source=manual, confidence=1.0)` |
| `POST /requests/{id}/deal` | `purchase_confirmation_service.confirm_purchase_for_request` — тот же путь, что подтверждение ботом |
| `POST /requests/{id}/cancel` | `deal_service.cancel_request` |
| `POST /requests/{id}/lookup` | `publish_price_list_price_safe` + `price_service.lookup_approved_price_list` + `record_lookup_misses` |
| `POST /requests/{id}/cheaper` | `channel_sku_price_service.publish_cheaper_channel_price` |
| `POST /requests/{id}/bargain` `[RFQ]` | `bargain_service.start_bargain` (текст — только `TEMPLATES`) |
| `POST /requests/{id}/recheck` `[RFQ]` | `recheck_service.schedule_recheck` |
| `GET /pending-items`, `…/bind`, `…/ignore` `[RFQ]` | `supplier_review_service` + `application.manual_bind.manual_bind_message` |
| `GET|POST /conversations…` | `client_transcript_service` + `admin_service.list_client_groups`; `GET /conversations?state=active|closed|all` и `PATCH /conversations/{chat_id}` → `ClientGroup.closed_at` |
| `POST /conversations/{chat_id}/ask` | синтетический `/ask` → `handle_employee_message` / `create_request` (владелец — через `create_request` и `suggested_employee_id`); служебные ответы эфемерны (`StaffOnlyGroupClient`) |
| `GET|POST /price/channels`, `/price/parser-status` | `parser_client` (ответ зачищается `scrub_secrets`) |
| `GET|POST /price/publish-channels` | `publish_channel_service` |
| `POST /price/morning-price` | `jobs_router._run_locked(session, "morning-price", run_morning_price)` — тот же advisory lock, что у крона |
| `GET /price/supplier-bots` | `parser_client.list_bot_sources`; без парсера — локальное зеркало из `suppliers` |
| `GET /reports/{day\|week}`, `/reports/purchases` | `report_service.build_report` / `purchase_report_service` |
| `GET /stats` | плитки «Сводка дня» на обзоре владельца: `client_group_scope_conditions` + `OPEN_REQUEST_STATUSES` + `purchase_report_service.purchase_totals_for_day` |
| `GET /dead-letters`, `…/replay`, `…/close` | `dlq_service` |
| `GET /labels` | `labels.payload()` — единственный публичный маршрут: подписи нужны экрану отказа, где сессии ещё нет |
| `GET /conversations/unread`, `POST /conversations/{id}/read` | `client_transcript_service.unread_by_chat` / `mark_chat_read` — личная метка прочтения (`0040`) |
| `GET /requests/batches`, `/batches/{id}/confirm\|cancel`, `/batches/{id}/items/{id}` | `batch_request_service` — тот же пакетный флоу, что у бота |
| `POST /requests/{id}/parser` | `publish_parser_price_safe` + `price_service.lookup_approved_price_list` + `record_lookup_misses` |
| `GET /groups`, `GET\|PUT /employees/{id}/groups` | `admin_service.list_client_groups` + `ClientGroupAssignment` (`0039`) |
| `GET /price/current`, `/price/drafts…`, `…/approve\|reject` | `price_service` + `admin_service` — утверждает прайс по-прежнему владелец |
| `GET\|PATCH /price/supplier-bots…`, `…/collect`, `…/resolve-peer` | `parser_client` + зеркало состояния в `suppliers`; создание источника остаётся в меню бота |
| `POST /menu-button` | `TelegramClient.set_chat_menu_button`, только при заданном `MINIAPP_URL` |
| `DELETE /menu-button` | `TelegramClient.reset_chat_menu_button` — убрать web_app у бота |

При `SUPPLIER_RFQ_ENABLED=false` и `AUTO_PUBLISH_FIRST_VALID_PRICE=true` общий
`create_request` (и `/ask` из группы, и `POST /conversations/{id}/ask`) после промаха
утверждённого прайса вызывает `publish_parser_price_safe` до записи промаха в
`record_lookup_misses`.

Мини-апп не только читает: `POST /requests` создаёт заявки, `setprice` — `Quote`
(`quote_service.upsert_quote`, `source=manual`, `confidence=1.0`), `deal` — `Deal`,
`PATCH /conversations/{chat_id}` — завершает беседу отдельным полем `ClientGroup.closed_at`
(`0041`), не трогая kill-switch `active`,
а при включённом RFQ `bargain` пишет поставщику шаблоном из `TEMPLATES`. Отличий от
бота здесь нет никаких — это те же вызовы и те же поля.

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

Честно про остальное: `readmodel.py` и `serialize.py` — это собственные запросы и
собственная сериализация мини-аппа (формы списков, пагинация, джойники для карточек).
Бизнес-решения они не принимают: право на цену, выбор лучшей цены, сделка и публикация
остаются в сервисах бота, а тут только «что показать в строке».

## 7. Транскрипт клиентских бесед

Новая таблица `client_group_messages` (миграция `0037_client_group_messages`,
тогда head был `0041_client_group_closed_at`; сейчас head `0042_price_list_items`) — потому что в `messages_in`/`messages_out`
`supplier_id` `nullable=False`, а клиентская группа к ним не привязывается.
Три миграции поверх — уже про сам экран: `0038_miniapp_submissions` (актор-скоуп
дедуп создания заявок: двойной тап по «Создать» не плодит дубли),
`0039_client_group_assignments` (какому сотруднику открыта какая группа),
`0040_client_group_reads` (личная метка прочтения → счётчик «непрочитано»);
`0041_client_group_closed_at` — поле завершённости беседы (`closed_at`).

- Поля: `chat_id`, `client_group_id`, `direction` (`inbound`/`outbound`), `tg_message_id`,
  `from_telegram_id`, `actor_telegram_id`, `dedupe_key`, `text`, `sent_at`.
  «Доставлено» на экране — это `tg_message_id IS NOT NULL`, отдельного статуса нет.
- Индексы: частичный unique `(chat_id, tg_message_id) WHERE tg_message_id IS NOT NULL`,
  частичный unique `dedupe_key WHERE dedupe_key IS NOT NULL`, `(chat_id, id)` для ленты.
- Исходящий ответ: INSERT в `telegram_outbox` по `dedupe_key`
  (`kind="miniapp_client_reply"`), дальше — существующий воркер доставки.
- Хук вебхука — одна строка в `webhook_router._route_message`, под `if
  get_settings().miniapp_enabled`, внутри `try/except` с `logger.warning`: падение
  транскрипта не может сломать обработку сообщения.
- Сотрудник видит группы из явного `client_group_assignments` (`0039`), владелец — все;
  владелец может выдать и отозвать доступ (`GET|PUT /employees/{id}/groups`, аудит
  `miniapp_employee_groups`).
- Исходящий ответ уходит через outbox (`record_outbound_reply`), доставку фиксирует
  существующий воркер, аудит — `miniapp_client_reply_delivery`; на экране «доставлено»
  появляется, когда воркер проставил `tg_message_id`.
- Завершённая беседа — это `ClientGroup.closed_at IS NOT NULL` (миграция `0041`, PATCH
  `/miniapp/conversations/{id}`), а не новый статус и не выключение группы: `ClientGroup.active`
  остаётся kill-switch владельца для бота и завершением не трогается. Ленту фильтрует
  `list_conversations(closed=…)`, порядок — открытые первыми. Отправка и чтение в завершённой
  беседе работают (архив ленты, а не выключатель доставки); клиенту при закрытии не пишется
  ничего (закреплено тестом `mock_telegram.sent == []`). Беседа возвращается в активные сама —
  входящим сообщением клиента (`record_client_group_message`) или публикацией цены
  (`first_price_publication_service`): реальное деловое событие не должно прятаться в архиве.
  `unread_total` считается только по открытым беседам (per-chat счётчики — по всем, чтобы
  «Завершённые» показывали свою метку). Закрытие/возврат пишут строку `admin_audit`
  (`record_admin_mutation`, action `miniapp_chat_state`) плюс `log_action`
  (`chat_close`/`chat_reopen`).

## 8. Экраны

Телефон не менять: одна колонка, нижняя навигация, ≤420 px — уплотнённые поля.
С ПК окно мини-приложения горизонтальное и тянется за шириной окна, без потолка
`68ch` / `78ch` в `styles.css`. Половина экрана и полный экран показывают те же
экраны: меню сбоку, контент на всю оставшуюся ширину, без обрезки и без пустой
полосы по центру. Ориентир — ширина окна, не user-agent. С 700 px одно правило:
меню слева (`clamp(160px, 17vw, 232px)`), `.view` с `max-width: none` на всю
оставшуюся ширину. Сводка, плитки статистики и поля форм набирают колонки через
`auto-fit`; строки списков остаются на всю ширину, метаданные уходят вправо.
Мера текста — у `.cardtext` (`84ch`), не у колонки. Цвета — `--tg-theme-*` с
`color-mix`-фолбэком, `color-scheme` выставляется из темы Telegram, поэтому родные
виджеты (списки, чекбоксы, скролл) не светятся в тёмной теме. Панели и карточки
используют собственные `--glass-*` токены (`backdrop-filter` с фолбэком на плотный
фон при `prefers-reduced-transparency: reduce`). Шрифт системный, библиотек и
файлов-картинок нет: пиктограммы меню — inline-SVG маски в `styles.css`, цвет берётся
из `currentColor`.

Вес первой загрузки контролирует `test_first_load_stays_under_budget` в
`backend/tests/test_miniapp_serves_static.py`: `BUDGET_BYTES = 112 KiB` (сырой
суммарный размер `index.html` + `app.js` + `styles.css`) и `WIRE_BUDGET_BYTES = 46 KiB`
(gzip level 9). Слой стеклянных токенов в `styles.css` увеличил CSS относительно
снимка 2026-12-06; лимит поднят осознанно, без React-сборки.
Запас — 12 байт, поэтому иконки у кнопок действий были сняты: маски ели бюджет
быстрее, чем росла польза.

Фронтенд — три файла без сборки. Контракт DOM (роутер, парсер bot-HTML, подписи,
формы, фильтры ленты и жидкая раскладка окна) проверяет `backend/tests/miniapp_web_regression.test.cjs`: 41 тест в
`node:vm`-песочнице с подставным DOM.

Сотрудник: Мои заявки, Новый запрос, Клиентские беседы, Прайс (+ Неразобранные ответы
при RFQ). Владелец дополнительно: все заявки, Новые чаты (привязка), Отчёты,
Поставщики, Сотрудники, Наценки, Ошибки системы (+ Business при RFQ). Всего пунктов
меню: сотрудник 4 (5 при RFQ), владелец 10 (12 при RFQ); в нижней панели пять —
остальное под «Ещё».

Пусто / загрузка / ошибка — по одной русской фразе; деструктивные действия — одно
подтверждение; после успеха показывается **тот же текст**, что прислал бы бот.
Смена экрана: скелетон только при смене пути, фокус уходит на заголовок `h1`,
непрочитанные счётчики приходят с `/conversations/unread`.
Лента бесед открывается на «Активных», рядом чип «Завершённые» (выбор виден по
`aria-pressed="true"` — состояние и CSS, и скринридер); в шапке беседы —
«Завершить» (с подтверждением)/«Вернуть»; статуса в строке списка больше нет.
Русских литералов в `app.js` нет: подписи приходят из `/session` (`labels.py`), а до
отказа — из публичного `GET /miniapp/labels`; совпадение с клавиатурой бота проверяет
`test_miniapp_labels_match_bot.py`.

## 9. Как посмотреть локально

```bash
# 0. env стенда — в файл вне репозитория и экспортом, НЕ в .env:
#    приложение читает env_file=(".env", "../.env"), и в ../.env лежит БОЕВОЙ
#    DATABASE_URL (Supabase) и настоящий TELEGRAM_BOT_TOKEN.
cat > ~/miniapp_stand.env <<'EOF'
export DATABASE_URL=postgresql+asyncpg://zakupki:changeme@127.0.0.1:5432/zakupki_demo
export TELEGRAM_BOT_TOKEN=0000000000:STAND-FAKE-TOKEN WEBHOOK_SECRET=stand-fake METRICS_TOKEN=stand-fake
export MINIAPP_ENABLED=true MINIAPP_COOKIE_SECURE=false
export MINIAPP_DEMO_SEED=1
export SUPPLIER_RFQ_ENABLED=false
export SCHEDULER_ENABLED=false SCHEDULER_EXPECTED=false
export WEBHOOK_ASYNC_ENABLED=false OUTBOX_DELIVERY_ENABLED=false CLIENT_PRICE_INLINE_DELIVERY=false
export PARSER_API_URL= PARSER_API_TOKEN=
export PRICE_PUBLISH_CHAT_IDS=-1009999999999
export PRICE_APPROVAL_CHAT_IDS= ANALYTICS_CHAT_ID= ADMIN_ALERT_CHAT_ID=
export PRICE_LIST_MAX_AGE_HOURS=26
EOF
# 1. все команды стенда — в одной оболочке с этим экспортом (shell между вызовами сбрасывается)
set -a; . ~/miniapp_stand.env; set +a
# 2. миграции (head 0040_client_group_reads) + демо-данные
uv run alembic upgrade head
uv run python -m scripts.seed_demo_miniapp --reset
# 3. процес
uv run uvicorn app.main:app --port 8000
# 4. ссылка-подпись — тем же токеном, что у запущенного сервера
uv run python -m scripts.miniapp_dev_link --tg-id 9000000011   # владелец стенда
uv run python -m scripts.miniapp_dev_link --tg-id 9000000012   # сотрудник
```

Полученную ссылку открыть в браузере. Ссылка сама по себе credential: даёт доступ
под этим id на время окна `auth_date`, в чаты и логи её не кладут. Переменные
`DEMO_OWNER_TG_ID` и `DEMO_EMPLOYEE_TG_ID` (старые алиасы `SEED_*_TELEGRAM_ID` тоже
читаются) подставляют реальные telegram id владельца и сотрудника — тогда экран
открывается под своим аккаунтом; без них остаются зарезервированные id
9000000011-13. Сид не печатает `init_data`. Он стартует только при `MINIAPP_DEMO_SEED=1` из стендового env выше; без неё выходит и базу не открывает. На боевой Supabase его не запускать.

Ссылки владельца и сотрудника открывают в разных браузерах (или в разных профилях): кука
`miniapp_session` общая на весь профиль, поэтому вторая авторизация молча подменяет данные
первой вкладки — на показе это выглядит как «у сотрудника вдруг чужие группы».

Телефон: тот же стенд наружу через туннель (`cloudflared tunnel --url http://127.0.0.1:8000`
или `ngrok http 8000`), адрес туннеля — https, поэтому `MINIAPP_COOKIE_SECURE=true`
можно оставить включённым. Кнопку меню в клиенте ставит `POST /miniapp/menu-button`
из уже открытого экрана (владелец) — это единственный вызов `setChatMenuButton`
в обход BotFather.

Варианты интерфейса проверяются двумя процессами на одной песочнице:
`SUPPLIER_RFQ_ENABLED=false` — как в бою по умолчанию (без «Торга», «Перепроверить»,
«Неразобранных ответов» и Business), `SUPPLIER_RFQ_ENABLED=true` — наследованный RFQ-флоу,
где эти экраны и кнопки появляются. Разница только в этом флаге: меню и действия
сервер отдаёт из него, фронтенд ничего не угадывает.

Что на стенде выглядит поломкой, а поломкой не является: `/miniapp/price/channels`
отвечает 502, если `tg-channel-parser` не поднят — экран честно сообщает причину;
RFQ-маршруты отвечают 403 при `SUPPLIER_RFQ_ENABLED=false` — так и задумано.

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
# мини-апп целиком (16 файлов тестов)
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u NODE_USE_ENV_PROXY \
  PYTHONIOENCODING=utf-8 uv run pytest tests/test_miniapp_*.py -q

# контракт фронтенда: роутер, bot-HTML, формы, подписи — 40 тестов в node:vm
node --test tests/miniapp_web_regression.test.cjs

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
  routes/stats.py
  web/index.html web/app.js web/styles.css
backend/app/services/client_transcript_service.py
backend/app/services/price_actor_service.py        # экстракция, можно оставить
backend/app/migrations/versions/0037_client_group_messages.py
backend/app/migrations/versions/0038_miniapp_submissions.py
backend/app/migrations/versions/0039_client_group_assignments.py
backend/app/migrations/versions/0040_client_group_reads.py
backend/app/migrations/versions/0041_client_group_closed_at.py
backend/scripts/miniapp_dev_link.py
backend/scripts/seed_demo_miniapp.py               # только показ-стенд
backend/tests/miniapp_support.py
backend/tests/miniapp_web_regression.test.cjs
backend/tests/test_miniapp_ask.py
backend/tests/test_miniapp_auth.py
backend/tests/test_miniapp_batches.py
backend/tests/test_miniapp_flags_rfq.py
backend/tests/test_miniapp_close_conversation.py
backend/tests/test_miniapp_group_assignments.py
backend/tests/test_miniapp_labels_endpoint.py
backend/tests/test_miniapp_labels_match_bot.py
backend/tests/test_miniapp_menus.py
backend/tests/test_miniapp_money_is_string.py
backend/tests/test_miniapp_no_parser_credentials.py
backend/tests/test_miniapp_parser_action.py
backend/tests/test_miniapp_price.py
backend/tests/test_miniapp_requests.py
backend/tests/test_request_parser_step.py
backend/tests/test_miniapp_serves_static.py
backend/tests/test_miniapp_setprice_atomicity.py
backend/tests/test_miniapp_stats.py
backend/tests/test_miniapp_supplier_template_single_price.py
backend/tests/test_miniapp_transcript.py
docs/MINIAPP_EXPERIMENT.md                         # этот файл
```

Одной командой (из корня репозитория):

```bash
rm -rf backend/app/miniapp backend/app/services/client_transcript_service.py \
  backend/app/services/price_actor_service.py \
  backend/app/migrations/versions/003[7-9]_*.py \
  backend/app/migrations/versions/0040_client_group_reads.py \
  backend/scripts/miniapp_dev_link.py backend/scripts/seed_demo_miniapp.py \
  backend/tests/miniapp_support.py backend/tests/miniapp_web_regression.test.cjs \
  backend/tests/test_miniapp_*.py docs/MINIAPP_EXPERIMENT.md
```

### Изменённые файлы и их реверт

| Файл | Строка | Что добавить/убрать при откате |
|---|---|---|
| `backend/app/main.py` | +3 | импорт `from app.miniapp.router import router as miniapp_router` и `app.include_router(miniapp_router)` |
| `backend/app/config.py` | +5 | `miniapp_enabled`, `miniapp_url`, `miniapp_cookie_secure` |
| `backend/app/db/models.py` | +99 | модели `ClientGroupMessage`, `ClientGroupAssignment`, `ClientGroupRead` (+ импорт в `__all__`, если был) |
| `backend/app/db/revision.py` | ±1 | `EXPECTED_ALEMBIC_REVISION` обратно на `"0036_supplier_bot_inbox"` (сейчас `0042_price_list_items`) |
| `backend/tests/test_migration_head_contract.py` | +3/−2 | expected head и позиция `0037`-`0040` в цепочке |
| `backend/app/telegram/webhook_router.py` | +5 и далее | хук `record_client_group_message` + импорт; эфемерные ответы в группе — через `app/telegram/staff_send.StaffOnlyGroupClient` |
| `backend/app/telegram/staff_send.py` | новый | `StaffOnlyGroupClient`, захват служебного `bot_text` для мини-аппа; при сносе мини-аппа файл оставить, если вебхук на него опирается |
| `backend/app/handlers/employee_home.py` | +13/−47 | вернуть `_OPEN` и инлайн-выбор поставщика; либо оставить рефакторинг |
| `backend/app/services/request_service.py` | +28/−1 и далее | `list_open_requests_for_employee` + `OPEN_REQUEST_STATUSES`; при `rfq_off` и `AUTO_PUBLISH_FIRST_VALID_PRICE` — `publish_parser_price_safe` после промаха прайса |
| `backend/app/services/purchase_report_service.py` | +22 | `purchase_totals_for_day` — общий счётчик выкупа за день для отчёта и плитки «Сводка дня»; при сносе мини-аппа безвредно остаётся |
| `backend/app/telegram/client.py` | +91/−3 | метод `set_chat_menu_button` и то, что ему помогает |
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
  backend/scripts/seed_demo_miniapp.py \
  backend/tests/miniapp_support.py backend/tests/test_miniapp_*.py \
  backend/tests/miniapp_web_regression.test.cjs \
  backend/app/migrations/versions/0037_client_group_messages.py \
  backend/app/migrations/versions/0038_miniapp_submissions.py \
  backend/app/migrations/versions/0039_client_group_assignments.py \
  backend/app/migrations/versions/0040_client_group_reads.py \
  docs/MINIAPP_EXPERIMENT.md
# 2. общие файлы — смотреть diff именно этого коммита и убирать его блоки вручную
git show b951b85 -- backend/app/main.py backend/app/config.py backend/app/db/models.py \
  backend/app/db/revision.py backend/app/telegram/webhook_router.py \
  backend/app/handlers/employee_home.py backend/app/services/request_service.py \
  backend/app/telegram/client.py .env.example deploy/nginx.conf.example README.md
```

Правки этой сессии (`labels.py`, `routes/session.py`, `web/app.js`, `web/styles.css`,
`scripts/seed_demo_miniapp.py`, `tests/test_miniapp_labels_endpoint.py`,
`db/revision.py`, `test_migration_head_contract.py`, этот файл и
`ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md`) пока не закоммичены: `git restore <файл>` возвращает их к
состоянию последнего коммита, новые файлы просто удаляются.

После сноса обязательно `uv run alembic downgrade 0036`, иначе БД останется с таблицами
`client_group_messages`, `client_group_assignments`, `client_group_reads` и
`miniapp_submissions`, которых в коде нет.

## 13. Итог проверки

Прогон 2026-12-07 (стекло + ask + шаг парсера в `create_request`), локальный PostgreSQL-песочница,
`backend/`. Ниже свежие цифры; прогоны 2026-12-06 (356 passed / DOM 40) и ранее остаются в истории ветки.

| Контур | Команда | Итог |
|---|---|---|
| Мини-апп | `uv run pytest tests -k test_miniapp -q` | **357 passed** (~6:20) |
| Мини-апп + head-контракт | `uv run pytest tests/test_miniapp_*.py tests/test_migration_head_contract.py -q` | см. строку выше + контракт head |
| ruff | `uv run ruff check app/miniapp app/services/client_transcript_service.py tests/test_miniapp_*.py tests/miniapp_support.py scripts/seed_demo_miniapp.py scripts/miniapp_dev_link.py` | **All checks passed** |
| mypy | `uv run mypy app --config-file pyproject.toml` | **29 ошибок в 9 файлах**, `app/miniapp/` — 0 (проверено 170 файлов) |
| DOM-регрессия | `node --test tests/miniapp_web_regression.test.cjs` | **41 pass / 0 fail** |
| Бандл | `test_first_load_stays_under_budget` | лимит **112 KiB** сырого / **46 KiB** gzip (стеклянный CSS) |

Предкоммитный прогон 2026-12-06 (тот же состав + `tests/test_price_list_instant_answer.py`,
локальный PostgreSQL, `backend/`): **381 passed** за 7:32, DOM **40 pass / 0 fail**,
scoped ruff — **All checks passed**, mypy — те же **29 ошибок в 9 файлах** (сверено с
`HEAD`: ни одна не из новых строк), бандл в Windows-чекауте **98 287 B** из 98 304.
`uv run ruff check app tests` даёт 13 ошибок и полный `mypy` — 29, но все они
присутствуют на `HEAD` (`tests/test_price_list_instant_answer.py:3 I001` проверен на
блобе `HEAD` — ошибка там была до правок), то есть коммит не ухудшает статический
базис; CI на `main` красный по этому же составу.

Все 29 — прежний профиль: `client_transcript_service.py` те же пять мест, сдвинутые
правками (98, 174, 179, 407, 423 — было 89, 164, 169, 397, 413), `first_price_publication_service.py:239`
— старый хелпер `_parser_staff_note`, не правки пятого захода. Ни одной ошибки в новых
строках `list_conversations`/`unread_by_chat`/PATCH.

Полный `python -m pytest tests -q` в этот прогон не запускался: трогались только
`app/miniapp/*`, `client_transcript_service.list_conversations` и их тесты. Baseline полного
прогона (2026-12-02: **12 failed, 932 passed,
4 skipped**) остаётся в силе — 12 падений совпадают с TEST-013 из
`ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md` (TEST-005/009 — Jev/binding/recheck, TEST-006 —
`test_migration_0008` на Windows ProactorEventLoop, TEST-012 — `test_approver_confirm…`,
`test_channel_sku_price_projection::test_morning_price_hook_writes_only_under_flag`,
`test_supplier_reply_binding::test_matching_product_text_binds_without_confirm`), и ни
одного из них в мини-апп-наборе нет.

Разбивка мини-апп-набора (`--collect-only`): 18 файлов, 179 тест-функций, 350 кейса с
параметризациями — money_is_string 97, requests 52, price 45, transcript 40, batches 27,
flags_rfq 14, auth 14, group_assignments 13, labels_match_bot 7, serves_static 6, menus 6,
close_conversation 10, stats 4, parser_action 4, supplier_template_single_price 3,
setprice_atomicity 3, labels_endpoint 3, no_parser_credentials 2.

Что прогон не доказывает: живой Telegram-клиент (`send_message`, `setChatMenuButton`) и
внешний вид экрана. Экраны прокликаны в живом Chromium на стенде (см. 13.3); боевому боту
из этой сессии ничего не отправлялось, `TELEGRAM_BOT_TOKEN` стенда — фейковый.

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
о том же бюджете: `app.js` 81.3 КБ + `styles.css` 16.0 КБ + `index.html` 0.9 КБ.

### 13.2 Итерация 2026-12-05: показ-стенд и полиш

Что добавлено:

- `GET /miniapp/labels` — публичная раздача подписей: экран отказа говорит фразами,
  а не ключами (`test_miniapp_labels_endpoint.py`).
- `scripts/seed_demo_miniapp.py` — идемпотентный сид демо-данных (`--reset`),
  зарезервированные id `9000000xxx`, `init_data` не печатает.
- `EXPECTED_ALEMBIC_REVISION` переведён на `0040_client_group_reads`: лежал `0036`
  при четырёх существующих миграциях, поэтому `/ready` на стенде врал.

Полиш P0 (фронтенд): скелетон только при смене пути, фокус на `h1.title` после роута,
`role="alert"`/`role="status"` на баннере, успех исчезает сам, ошибка закрывается
касанием, `aria-invalid` + `aria-describedby="notice"` у полей, `maxlength` там, где
сервер всё равно режет строку, таймауты запросов через `AbortController` (20 с GET,
30 с POST) с формулировками `network_error` / `timeout_error`, `timeOf` в `дд.мм чч:мм`,
статусы и типы очередей через `humanize()` вместо сырых enum, экран отказа вместо
пустого экрана при сбое сети.

Полиш P1: `:active`/`:hover` и `-webkit-tap-highlight-color` (на телефоне это единственная
обратная связь до ответа сервера), `overscroll-behavior-y: none`, двухколоночные сводки
от 700 px, `color-scheme` из темы Telegram, красные счётчики непрочитанного в нижней
навигации, лента беседы открывается у последнего сообщения.

Отложено сознательно — упирается в `BUDGET_BYTES = 96 KiB` (запас 32 байта): иконки у
кнопок действий, отдельная тёмная тема помимо `--tg-theme-*`, разделители дат в ленте,
счётчик символов в поле сообщения, `<noscript>` и `meta description` в `index.html`.
Однострочные маски иконок стоили 4,6 КБ — поведение оказалось дороже украшений.

Попутно найденное на живом контуре: три ожидания в
`test_miniapp_group_assignments.py` (`mock_telegram.sent == []`) устарели — коммиты
`d333958` и `e3a3f66` научили бота слать в группу клиента «Запрос принят» и
«Цены в прайсе нет». Мини-апп вызывает тот же сервис, поэтому тест теперь сверяет ровно
эти две строки и по-прежнему требует ноль сообщений поставщику. Это же подтверждает §1
на практике: правило изменилось в боте — экран изменился сам, без правки мини-аппа.
Ещё три мелкие правки типов: `readmodel.suggested_employee_id` возвращал `Any`,
`GET /groups` принимал `employee_id: int | None`, `_ActorReplies` не совпадал с
`TelegramClientProtocol` (используется только `send_message` — отмечено cast-ом).

### 13.3 Живой проклик стенда (владеть + сотрудник, RFQ выкл/вкл)

Стенд: `uvicorn app.main:app --port 8000` с env-блоком из 9 (песочница `zakupki_demo`,
head `0040_client_group_reads`, сид 17 заявок), ссылка `scripts/miniapp_dev_link.py`.
Открыто в Chromium (встроенный браузер), навигация — реальными кликами по `.navbtn`.

| Проверка | Что видно |
|---|---|
| Вход владельца | `POST /session` 200, cookie `miniapp_session`, `nav` = 10 экранов, флаги `manual_price_use_markup`, `supplier_bot_business_channel_enabled` |
| Вход сотрудника | своя навигация `requests,new,conversations,price,more`, заявка открыта на «Заявках», список уже (9 строк против 13 у владельца) |
| Экраны владельца | Обзор 12 строк · Прайс «Утверждённый прайс» · Заявки 13 · карточка #940904 · Пакеты 2 · Беседы 3 · тред «Стройтехника, база» (6 пузырей, 3 входящих, поле ответа) · Ещё 8 пунктов · Поставщики 4 · Сотрудники 3 (с неактивным) · Наценки 16 · Ошибки системы 4 · Новые чаты 3 карточки · Отчёты 3 · «Новый запрос» 3 поля |
| Фокус после роута | `document.activeElement` = `H1` на каждом экране |
| Подтверждение отказа | «Отменить заявку» → `dialog.open` через `showModal()`, кнопки «Отмена»/«Подтвердить» (действие не отправлено) |
| Deep link | перезагрузка с `#/requests/940904` восстанавливает экран (роут читает hash при boot; присвоение `location.hash` из консоли не навигирует — переходы только кликом или BackButton) |
| Пустой результат | фильтр «Поиск» = `zzz-net-takogo` + «Найти» → «Ничего не найдено.» и пагинация «Назад · Страница 1 · Далее» (фильтр применяется по submit, не на каждое нажатие) |
| Обрыв сети | подменённый `fetch` → h1 «Экран не загрузился», полоса «Нет связи с сервером. Данные на экране сохранены; попробуйте…», `aria-busy` сброшен, залипших `disabled`-кнопок нет; следующий экран грузится как обычно |
| Отказ | битый `init_data` → `POST /session` 403 и экран «Доступ закрыт» подписью из `GET /labels` (ключ не показывается) |
| RFQ | `SUPPLIER_RFQ_ENABLED=false`: в «Ещё» 8 пунктов, на карточке «Проверить парсер», «Зафиксировать сделку», «Отменить заявку», «Задать цену вручную». `=true`: добавляются «Неразобранные ответы» и «Business», на карточке — «Отправить новую цену», «Торг», «Перепроверить» |
| Лента беседы | «ООО «Ромб» — закупки»: 8 пузырей, поле «Сообщение клиенту», кнопки «Ранее» и «Последние сообщения» обе `disabled` при `has_more=false` (сообщений меньше страницы) |
| Задать цену | «Задать цену вручную» — инлайн-форма прямо на карточке: `input type=text` + «Применить», POST не уходит, пока не нажмёшь «Применить» |
| Фиксация сделки | «Зафиксировать сделку» ведёт на экран `#/requests/940904/deal`: заголовок «Зафиксировать закупку», подсказка «Все поля необязательны…», кнопка «Проверить и зафиксировать»; в журнале сети — только GET, POST нет |
| Геометрия | `#notice` без текста: высота 0, паддинга нет → пустая полоса не видна; горизонтального переполнения нет (вьюпорт 616×570) |
| Приклеенная голова | «Стройтехника, база»: `section.chat > .screen-top` в `position: sticky`; при `scrollY = 575` голова держится `top: 0`, а первый пузырь уехал на `−365`; высота головы 122 px из 570; кнопки «Новый запрос» и «Назад» внутри приклеенного блока; на «Обзоре» тот же `.screen-top` остаётся `position: static` |
| Строка пузыря | `.stamp` = только время («29.11, 06:36», «03.12, 06:36»); статус доставки и слово «Входящее» из ленты убраны |
| Сводка дня | «Обзор»: первой идёт плитка `.stats` (`grid-column: 1 / -1`) с четырьмя `.stat` — «2 · Чатов открыто», «13 · Заявки в работе», «4 · Завершено заявок», «172 000 ₽ · Выкуплено сегодня · Сделки: 1»; `GET /miniapp/stats` 200, все четыре плитки по 83 px, переполнения нет; у сотрудника плитки нет и обращения к `/stats` тоже |
| Чипы ленты бесед | «Беседы»: `['Активные [chip on]', 'Завершённые [chip]']` — выбран chip виден классом `on`; клик по «Завершённые» даёт единственный запрос `?state=closed`, строка помечена «Завершён · Сообщения: 0» |
| Запрос из беседы | в теле чата форма «Запрос» + «Спросить» → `POST /miniapp/conversations/{id}/ask` (тот же путь, что `/ask` в группе); полный экран «Новый запрос» остаётся в меню |
| Завершение беседы | в шапке активного чата `['Завершить', 'Назад']`; клик → `PATCH /miniapp/conversations/-1009000000001` **200**, notice «Беседа завершена и скрыта из активных.», лента активных сократилась до одной строки, кнопка стала «Вернуть»; возврат → notice «Беседа снова в активных.» |
| Честность счётчика | та же операция на обзоре: `chats_open` 2 → 1 → 2 (`GET /miniapp/stats`); API: `state=active` 2, `state=closed` 1, без фильтра 3, `state=bogus` 422, `unread_total` = 2 при любом фильтре |
| Консоль | 0 `error`/`warn` после гейта `BackButton` |

Правка по показу (2026-12-05, второй заход): в чате шапка с названием клиента и кнопками
приклеена, а под пузырём остаётся время отправки. `screenNode` теперь кладёт `header` и
`.actions` в один `div.screen-top` (обёртка есть на всех 27 экранах, `position: sticky`
включается только под классом `chat`, `z-index: 5` — ниже `#notice` с его 6) и принимает
необязательный 4-й аргумент с классом. `deliveryLabel()` удалена; ключи `delivery_*` и
`incoming` в `UI_TEXTS` оставлены: `delivery_uncertain_help` и `check_delivery` по-прежнему
живы в жёлтой карточке после отправки.

За что это заплачено: старое недоставленное сообщение в истории теперь ничем не отличается
от доставленного — сигнал о сбое остаётся только в момент отправки (toast + карточка
«Результат отправки неизвестен»). Второе: минус 218 Б в `app.js` и плюс 259 Б в
`styles.css`, итог был 98 272 из 98 304 — запас 32 байта, и следующая правка интерфейса
потребовала либо зачистки комментариев, либо разговора о бюджете.

Правка по показу (2026-12-05, третий заход): на обзоре владельца — «Сводка дня». Новый
`GET /miniapp/stats` (только владелец) отдаёт `chats_open`, `requests_active`,
`requests_closed`, `deals_today` и `purchase_amount` строкой. Сумма выкупа взята из
`purchase_report_service.purchase_totals_for_day` — того же кода, что печатает отчёт закупок
в группе, а не из нового SQL; границы дня считает `settings.tz`. Заявки делятся на «в работе»
и «завершено» по `OPEN_REQUEST_STATUSES`, беседы — по `client_group_scope_conditions()` плюс
`ClientGroup.active`, то есть тем же условиям, что видит список бесед. Плитка — первый слот
`Promise.allSettled`, поэтому её отказ рисует только `.section-error` и не съезжает на
остальные карточки. Сид кладёт одну выкупленную сделку на сегодня (`E_DEAL + 3`): без неё
плитка на показе нулевая.

Заплачено за это: +676 Б в `app.js` и +601 Б в `styles.css` крыты зачисткой 26 комментариев
(смысл остался, формулировки короче), итог 98 194 из 98 304 — запас 110 байт.

Правка по показу (2026-12-06, четвёртый заход): беседы можно завершать, чтобы лента не
росла. Сознательно без новой миграции и без нового статуса — используется штатный
`ClientGroup.active`, который уже выключает отправку (`_require_chat(sending=True)` → 409)
и уже считается в плитке «Чатов открыто». `list_conversations` получил параметр
`active: bool | None` с дефолтом `None`: единственный вызов — маршрут, а счётчики и старые
вызовы обязаны видеть все группы, иначе фильтр случайно спрятал бы строки там, где его не
просили. Тело — `ChatStateIn{active: bool}`; не-boolean даёт 422, чужая или несуществующая
группа — 403/404 через ту же `_require_chat`, что и остальные операции с беседой. Подписи
(8 ключей: `chat_close`, `chat_reopen`, `chat_closed`, `chat_closed_ok`, `chat_reopened_ok`,
`chat_filter_active`, `chat_filter_closed`, `chat_inactive`) — в `UI_TEXTS`, в `app.js`
русского нет. `chat_inactive` переформулирован («завершена» вместо «выключена»); тесты на
старую строку не опирались. Фильтр только у ленты: `unread_total` считается по всем доступным
беседам, поэтому чип не прячет непрочитанное и вкладка не врёт о нём. Закрытой группе ничего
не отправляется — закреплено `mock_telegram.sent == []`.

Заплачено за это: −203 Б в `app.js` (укорочено ~20 кириллических комментариев, смысл тот же)
и +216 Б в `styles.css` (правило `.chip.on`), итог 98 207 из 98 304 — запас 97 байт. Тесты:
`tests/test_miniapp_close_conversation.py` (6 кейсов: закрытие/возврат, чтение без отправки,
права сотрудника до и после `assign_group`, 422 на не-boolean, 422/404 на фильтр и цель) и
два кейса в `miniapp_web_regression.test.cjs` (лента открывается на `state=active`, чип меняет
запрос; закрытие шлёт `PATCH` с `{active:false}` и предлагает «Вернуть»).

Правка по показу (2026-12-06, пятый заход): «Завершить» больше не трогает `ClientGroup.active`.
На четвёртом заходе флаг гасил и бота: клиентское сообщение в «завершённой» группе молча не
обрабатывалось, а reopen был доступен только из мини-аппа. Теперь два разных состояния:
`active` — kill-switch владельца для бота (меню бота, `admin_service.toggle_client_group`),
`closed_at` (`0041`) — признак архивной ленты мини-аппа. `PATCH /conversations/{chat_id}`
принимает `ChatStateIn{closed: bool}`, идемпотентен, пишет `admin_audit`
(action `miniapp_chat_state`, previous/new state) и работает для сотрудника только по своим
группам. Завершённая беседа читается и отвечает: клиентские события сами возвращают её в
активные — входящее сообщение (`record_client_group_message`) и первая публикация цены
(`first_price_publication_service`); авто-возврат закреплён тестами. `unread_total` теперь
считается только по открытым беседам (per-chat метки — по всем). На фронтенде: чипы
переведены на `aria-pressed` (правило `.chip.on` заменено на `.chip[aria-pressed="true"]`),
строка списка потеряла статусную метку, закрытие получило подтверждение через штатный
`askConfirm` (новый ключ `confirm_chat_close`, осиротевший `chat_closed` удалён).
Head мини-аппа на том срезе был `0041_client_group_closed_at`. Сейчас `EXPECTED_ALEMBIC_REVISION` и `test_migration_head_contract.py` держат `0042_price_list_items` (каталог прайса, не экран бесед).

Заплачено за это: +27 Б в `app.js` (подтверждение) и −74 Б в `styles.css` (правило на
`aria-pressed` вместо класса), итог 98 234 из 98 304 — запас 70 байт. Тесты:
`tests/test_miniapp_close_conversation.py` переписан на 10 кейсов (закрытие/возврат +
аудит, идемпотентность, чтение и отправка в завершённой, права сотрудника, 422 на
не-boolean, 422/404 на фильтр и цель, автовозврат входящим, `unread_total` и плитка
по открытым), + кейс автовозврата ценой в `test_price_list_instant_answer.py`, + кейс
`closed: False` в транскрипт-тесте, 2 кейса `miniapp_web_regression.test.cjs` переведены
на `{closed: …}` и `aria-pressed`.

Поправка, найденная только кликами: `telegram-web-app.js` вне Telegram сообщает
`version = "6.0"` и **не** определяет `compareVersion`, а геттер `BackButton` сам печатает
`[Telegram.WebApp] BackButton is not supported in version 6.0` на каждое переключение
экрана. `syncBackButton` теперь сначала сверяет `parseFloat(bridge.version) >= 6.1` и только
потом трогает `bridge.BackButton`. В бою (WebApp 7.x) кнопка включается как раньше.

Ещё одна ловушка прогона: подпись ссылки строится тем `TELEGRAM_BOT_TOKEN`, который видит
**процесс сервера**. Если экспортировать переменные стенда в одной команде shell, а ссылку
генерировать в следующей (оболочка между вызовами сбрасывается), скрипт возьмёт токен из
`../.env` — это боевой токен, и сервер честно ответит 403. Поэтому §9 держит env-блок в
файле (`~/miniapp_stand.env`) и требует `. ~/miniapp_stand.env` в той же команде, что и
`miniapp_dev_link.py`. Тот же `../.env` указывает `DATABASE_URL` на Supabase — без
экспортированного `DATABASE_URL` песочница молча уедет в прод-БД, и 403 будет означать
«владельца нет в базе», а не «подпись не сошлась».

Третья мелочь той же темы: `miniapp_dev_link.py` печатает ссылку и строку-предупреждение. Если
сохранить вывод в файл и скормить файлу целиком (вместе со второй строкой), сервер получит битый
`init_data` и ответит «Доступ закрыт» — взять надо ровно первую строку.

Методическая ловушка проклика: `dispatchEvent(new MouseEvent("click"))` срабатывает и по
`disabled`-кнопке, а палец по ней — нет. Так первый заход «нашёл» пустую ленту после «Ранее»:
синтетический клик прошёл в выключенную кнопку, `page.before` выставился, старая страница
оказалась пустой и экран показал «Сообщений нет…». Проверка `btn.disabled` (см. строку
«Лента беседы» выше) показывает, что состояние недостижимо из интерфейса, — правку делать не
стали. Второй вывод для будущих прогонов: перед кликом читать `disabled`, иначе тесты ловят
воздух.

Второй нюанс показа: `miniapp_session` — одна cookie на весь браузер, не на вкладку. Если
открыть ссылку владельца и ссылку сотрудника в одном профиле, вторая авторизация молча
подменяет данные первой вкладки (сотрудник начинает видеть группы владельца, и наоборот). На
показе либо держи две роли на разных устройствах/профилях, либо перед переключением заново
входи по своей ссылке. На телефоне одного пользователя этого эффекта нет.

Найдено и оставлено как есть: строка карточки «Цена из прайса отправлена клиенту: 36400.00 ₽
в 09:36» приходит уже собранной из `backend/app/services/request_card_service.py:99`
(`{published.client_unit_price}` без форматирования) и показывается дословно — та же строка в
карточке бота у сотрудника. Мини-апп её не переписывает: экран повторяет переписку, а правка
общего бэкенд-сервиса требует согласия владельца. Формат `36 400 ₽` в остальных местах делает
`moneyOf()`.

Не проверено живьём: узкий мобильный вьюпорт 390×844 и скриншоты (пока панель Browser в
Qoder не открыта, surface не прикреплён — `innerWidth`/`documentElement.clientWidth`
читаются как 0; прогон 2026-12-06 дал ровно то же: клики, DOM и сеть видно, метрики макета
и PNG — нет); реальный парсер
(`/price/channels`, `/price/supplier-bots`) и настоящая доставка сообщений (токен стенда
фейковый, `OUTBOX_DELIVERY_ENABLED=false`). Это остаётся рукой владельца: туннель + телефон.

Ссылка стенда — credential: в ней сидит подписанный `init_data`, и в этой сессии одна
команда вывода случайно напечатала её в лог инструмента. Токен там фейковый и база песочная,
но правило прежнее: ссылку в чаты и логи не печатать, а при показе перегенерировать
(одноразовая).

## 14. Расхождения с остальной документацией

Правки в другие файлы не вносились (договорённость: актуализируется только этот документ).
Что в них сейчас не совпадает с кодом — список для будущей сверки:

| Файл | Место | Что сказано | Как сейчас |
|---|---|---|---|
| `README.md` | строка 28 | backend head `0037_client_group_messages` | head `0040_client_group_reads` (`0038_miniapp_submissions`, `0039_client_group_assignments` между ними) |
| `Техническая документация  бот для закупок.md` | строка 8 | backend head `0036_supplier_bot_inbox` | то же: `0040_client_group_reads` |
| `Техническая документация  бот для закупок.md` | строка 399 | «43 пути» у `/miniapp/*` | 74 обработчика (`grep -rEho "@[a-z_]*router\.(get\|post\|patch\|put\|delete)\(" app/miniapp \| wc -l`), включая `GET /miniapp/labels` |
| `ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md` | риски 18 и 21 (строки 221, 224) | «код несёт head `0037`», снос — `downgrade 0036` | head `0040`; снос мини-аппа требует отката трёх миграций подряд: `0040` → `0039` → `0038` → `0037` → `0036` |
| `ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md` | строки 175-176 | «ничего не закоммичено» | мини-апп в коммите `b951b85`; эта итерация лежит в рабочем дереве: 12 изменённых файлов + `scripts/seed_demo_miniapp.py` и `tests/test_miniapp_labels_endpoint.py` |
| `ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md` | строка 189 | «`tests/test_miniapp_*.py` — 70 passed» | снимок 2026-12-02; сегодня тот же набор — 18 файлов, 346 кейсов |
| `ИЗВЕСТНЫЕ_ПРОБЛЕМЫ.md` | строка 224 (риск 21) | «живого клиента Telegram и браузер визуально никто не проверял» | браузер проверен (13.1, 13.3); клиент Telegram и узкий мобильный вьюпорт — по-прежнему нет |
| `БЕЗОПАСНОСТЬ.md` | строки 60-61 | «при `MINIAPP_ENABLED=false` все `/miniapp/*` отдают 403» | 403 — только бизнес-маршруты. `GET /miniapp/labels` и статика из allowlist трёх файлов отвечают и при выключенном мини-аппе: иначе экран отказа показывает ключи вместо русских фраз (`test_miniapp_labels_endpoint.py`, `test_miniapp_serves_static.py`) |

Верно и без правок: `MINIAPP_ENABLED=false` по умолчанию (`README.md:17`,
`Техническая документация…:129,1064`), cookie-атрибуты и HMAC-правила (`БЕЗОПАСНОСТЬ.md:48-59`),
зачистка ответа парсера (`scrub_secrets`).

