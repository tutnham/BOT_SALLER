# Технический промт: блоки D, E, F (после закрытия A–C)

Документ для агента-исполнителя. Базовый контекст: `CLAUDE.md`, `AGENTS.md`, `docs/OPTIMIZATION_PROMPT.md`, `docs/OPTIMIZATION_REMAINING.md`.

**Предусловие (выполнено в репозитории):**
- Backend pytest: `cd backend && python -m pytest -q --tb=line` → **0 failed** (допустимы `skip` с `rfq_removed`).
- Alembic backend head: **`0045_request_ai_decisions`** (`EXPECTED_ALEMBIC_REVISION` в `backend/app/db/revision.py`).
- Parser: `/posts` с UNION по `post_date` / `edited_at`; head parser **`0014_drop_parser_ai_results`**.
- Jev SKU заявок: `request_ai_decisions`, `request_sku_jev_service` (Noul + Choice), shadow report, `test_request_sku_jev_service.py`.
- Supplier RFQ inbound **не восстанавливать**. DM `ask`/`bargain`/`recheck` в outbox → `dead` — норма.

**Порядок:** D → E → F. Один блок — один коммит по команде владельца. **Push без явного запроса не делать.**

**Статус исполнения (2026-12-16):** D, E и **F (код)** закрыты; в prod остаётся вручную `RETENTION_DRY_RUN=false` на scheduler после стабильности. D.4 (group ingest) не делали.

---

## Общие правила исполнения

1. Перед кодом прочитать `CLAUDE.md` и затронутые runbook: `docs/RETENTION.md`, `docs/JEV_RUNBOOK.md`, `docs/PRICE_PUBLICATION_RUNBOOK.md`, `shop-bot/README.md`.
2. Деньги — только `Decimal`. LLM/Jev — только структурированный вывод с Pydantic; Jev не считает цены и не создаёт `Deal`.
3. Схема БД — только Alembic (отдельные цепочки `backend/app/migrations` и `tg-channel-parser/app/migrations`).
4. Любое удаление флагов/API согласовать с miniapp: не оставлять «битые» экраны и 500 на `GET /me`.
5. После каждого блока: целевой pytest + при необходимости ручной чеклист (без деплоя prod из агента).

---

## Блок D — продуктовый хвост RFQ (опционально, P2)

**Цель:** убрать мёртвый UX и конфиг вокруг выключенного RFQ; не возвращать рассылку поставщикам; при необходимости заложить **узкий** ingest котировок из групп поставщиков без полного `supplier_messages`.

### D.1 Инвентаризация (обязательный первый шаг)

Составить таблицу в ответе агента (не обязательно в git):

| Область | Что искать |
|--------|------------|
| Backend handlers | `employee_home.py`, `employee_commands.py`, `admin_menu.py`, `start_handler.py`, `owner_commands.py` — `supplier_rfq_enabled`, pending inbox, bargain/recheck |
| Miniapp | `backend/app/miniapp/labels.py`, `web/app.js`, `config_gate.py`, `routes/admin.py` — nav `pending`, фильтры статусов bargaining/recheck |
| Config | `backend/app/config.py` — `supplier_rfq_enabled`, `supplier_bind_*` |
| Templates | `messages_ru.py` — ключи help/bargain/recheck, не используемые в runtime |
| Telemetry | `telemetry.py` — метрики RFQ, если больше не пишутся |
| DB | таблицы bind/sessions остаются для истории; **новые** миграции только если явно удаляем колонки API |

Критерий: при `SUPPLIER_RFQ_ENABLED=false` (дефолт в `conftest` и prod) пользователь не видит тупиковых кнопок и не получает пустых экранов с ошибкой.

### D.2 UI / miniapp (рекомендуемый минимум)

1. **`labels.py` / `nav_for`:** при выключенном RFQ не отдавать пункт `pending`; статусы `bargaining`/`recheck` в фильтрах — скрыть или оставить read-only для старых заявок (согласовать с `serialize.py`).
2. **`app.js`:** упростить `rfqEnabled()` — не полагаться на наличие `pending` в nav как косвенный признак; единственный источник — `flags.supplier_rfq_enabled` с бэкенда.
3. Удалить или заглушить экраны `bargain` / `recheck` / `pending_replies` так, чтобы маршруты показывали `rfq_disabled` без вызова удалённых API.
4. **`test_miniapp_menus.py`**, **`test_miniapp_labels_match_bot.py`**, **`test_admin_menu.py`** — обновить корпус ожиданий; не добавлять RFQ-кнопки в «золотые» списки.

### D.3 Конфиг и API (осторожно)

**Вариант A (мягкий, по умолчанию):** оставить `supplier_rfq_enabled` в config и `GET /me` для обратной совместимости мини-аппа; документировать «всегда false в prod».

**Вариант B (жёсткий):** удалить поля из `Settings`, `config_gate`, miniapp types; major bump внутреннего API; обновить все тесты.

Перед B — спросить владельца. Без ответа делать **вариант A**.

`supplier_bind_*` не трогать, пока используются Business/bind flow или read-only аудит в админке (проверить grep по `supplier_bind`).

### D.4 Supplier group ingest (только по явному «да» владельца)

Если нужны котировки из **групп поставщиков** без RFQ:

- **Не** восстанавливать `supplier_messages.handle_reply` и полный LLM-bind в DM.
- Отдельный узкий модуль, например `supplier_group_price_ingest_service.py`:
  - вход: webhook сообщение в whitelisted supplier group (уже есть маршрутизация / `supplier_bot_inbox` — сверить с живым путём);
  - разбор: regex + существующий price parser / низкий confidence → алерт персоналу, не клиенту;
  - запись: `quotes` + `QuoteSource` по правилам `quote_service` / `daily_sku_price_service`;
  - **запрет:** шаблоны с ценами конкурентов, автоматический `Deal`, публикация клиенту без `first_price_publication_service` / прайса.
- Тесты: unit на парсер строки; integration без MTProto.

Если владелец не просил ingest — **пропустить D.4**, только D.2–D.3.

### D.5 Приёмка блока D

- `cd backend && python -m pytest -q tests/test_miniapp_*.py tests/test_admin_menu.py tests/test_config.py`
- Ручной сценарий: miniapp под сотрудником — нет «Ожидают ответа», bargain/recheck не ломают навигацию.
- Документ: короткая вставка в `OPTIMIZATION_REMAINING.md` (статус D) или комментарий в PR.

---

## Блок E — shop-bot / витрина (P1)

**Цель:** подтвердить регрессии после оптимизаций sync (`row_hash`, early-exit, `family` в SQL каталога, фоновая доставка заказов в staff chat).

### E.1 Автотесты

```bash
cd shop-bot && python -m pytest -q --tb=short
cd shop-bot && ruff check .
```

При падениях — чинить по факту лога; не ослаблять assert без причины.

Покрыть явно (если тестов нет):

| Поведение | Где смотреть |
|-----------|----------------|
| Повторный sync того же `draft_id` без изменения `row_hash` не переписывает лишнее | `sync_service.py` (`_row_hash`, сравнение с `shop_products.row_hash`) |
| Изменение цены/sku в прайсе обновляет витрину | `test_flow.py` / добавить кейс |
| `GET /api/catalog?family=...` (или актуальный query) фильтрует SQL, а не только Python | `routes.py` `_catalog_family_sql` |
| Заказ: idempotency, staff retry, `staff_message_id IS NULL` | `test_auth_orders_photos.py` |
| Фоновая доставка карточки заказа не блокирует HTTP | код доставки после commit (grep `create_task` / worker в shop-bot) |

### E.2 Сборка мини-аппа

```bash
cd client-bot && npm ci && npm run build
```

Убедиться, что `shop-bot/Dockerfile` копирует `dist` в `WEB_DIR`. **Не править** `client-bot/src/components/liquid-glass/`.

### E.3 Стендовый чеклист (оператор / агент с URL)

Выполняется на Coolify-стенде с утверждённым прайсом и тестовым ботом:

1. Каталог: выбор family/query → поколение → карточка (цвет, память, sim).
2. Корзина → `POST /api/orders` → карточка в `SHOP_STAFF_CHAT_ID` (или retry).
3. Утвердить тот же `draft_id` без смены хеша строк → sync лог **early exit** (нет массового UPDATE).
4. Изменить `our_price` одной позиции в прайсе → после sync цена на витрине обновилась.
5. `GET /ready` shop-bot — 200 при живой БД.

Зафиксировать результат в комментарии к коммиту E (стенд пройден / не пройден и почему).

### E.4 Приёмка блока E

- `shop-bot` pytest зелёный; `npm run build` зелёный.
- Нет регрессии чтения `price_list_drafts` / `price_list_items` (только SELECT, без записи в backend-таблицы кроме `shop_*`).

---

## Блок F — ops после недели стабильности (P3)

**Цель:** безопасно включить ретеншн и убрать хвосты данных после отключения RFQ; не трогать финансовую историю.

**Жёсткое условие:** блок F в prod только после **≥7 дней** без инцидентов по ценам/outbox/`/ready` (владелец подтверждает в чате). Агент может подготовить код/доки раньше, но **не** выставляет `RETENTION_DRY_RUN=false` в prod без явной команды.

### F.1 Миграции и схема

1. Prod/staging: `cd backend && alembic upgrade head` → **`0045_request_ai_decisions`** (если ещё не накатано).
2. Parser: head **`0014_drop_parser_ai_results`** на parser DB.
3. Убедиться, что таблицы `supplier_rfq_*` отсутствуют (0044). Backup старых RFQ-данных не нужен, если таблицы уже drop и бизнес согласен.

### F.2 Ретеншн (`docs/RETENTION.md`)

1. Проверить ночные записи `admin_audit_log` с action retention / dry-run counts.
2. Сверить объёмы: `webhook_inbox` done, `telegram_outbox` sent, `parse_cache`, старые `price_list_drafts`, `job_runs`.
3. После подтверждения владельца: **`RETENTION_DRY_RUN=false`** на **backend-scheduler** (cron 03:30 `TZ`), не на web.
4. Мониторить первые 3 ночи: алерт при сбое retention (`alert_on_failure`); backlog может уходить пачками `RETENTION_BATCH_SIZE`.

### F.3 `parse_cache` и RFQ

1. Grep `parse_cache` / kind **`supplier_reply`** (и связанные kinds): кто пишет после удаления RFQ.
2. Если writer отсутствует — retention уже чистит по возрасту; задокументировать в `RETENTION.md` один абзац «после RFQ kinds X только исторические».
3. Если writer ещё есть — удалить вызовы или перевести на новый ingest (блок D.4); иначе не включать агрессивный retention по cache.

### F.4 Coolify / scheduler (сверка, не слепое изменение UI)

| Сервис | `SCHEDULER_ENABLED` | `SCHEDULER_EXPECTED` |
|--------|---------------------|----------------------|
| backend web | false | true |
| backend worker | false | true |
| backend-scheduler | **true** | true |

Webhook/cron jobs только на scheduler. Сверить с `docker-compose.yml` и `СЕРВИСЫ.md`.

### F.5 Наблюдаемость

- `GET /ready`, `/health/details`, `/metrics` — по `docs/OBSERVABILITY.md`.
- Пороги: `zakupki_inbox_dead`, `zakupki_outbox_uncertain`, heartbeat worker при `AUTO_PUBLISH_FIRST_VALID_PRICE` или async webhook.
- Jev request SKU: shadow metrics / отчёт `python -m scripts.jev_shadow_report` — не включать `JEV_SHADOW_MODE=false` для заявок, пока в `request_sku_binding` не `promotion_ready_95_on_100` (≥100 решений и `auto_bind_rate` ≥ 0.95).

### F.6 Приёмка блока F

- Чеклист подписан владельцем (dry-run отчёт, даты, env).
- Нет роста `zakupki_inbox_dead` / client_price outbox после включения retention.
- Документ `OPTIMIZATION_REMAINING.md` обновлён: блоки A–F со статусом.

---

## Команда старта для агента (копипаст)

```
Прочитай CLAUDE.md, docs/OPTIMIZATION_BLOCKS_DEF_PROMPT.md, docs/RETENTION.md, shop-bot/README.md.
Реализуй блок D (вариант A для config, без D.4 unless user asked).
Затем блок E: shop-bot pytest + client-bot build; задокументируй стенд-чеклист.
Блок F: только подготовка (доки, grep parse_cache, чеклист ops) пока владелец не подтвердил неделю стабильности.
Один коммит на блок по команде. Push не делать.
```

---

## Промт для код-ревью (D–F)

Скопируй агенту/ревьюеру вместе с diff `2165b9e^..HEAD` (или `git log --oneline -5` + `git diff 4e08768..HEAD` если включать A–C отдельно; для **только D–F**: `git diff 4e08768..HEAD` минус parser/Jev из `4e08768`, либо `git show 2165b9e` + коммит F).

```
Ревью изменений блоков D, E, F оптимизации (после закрытия A–C в 4e08768).

Контекст: CLAUDE.md, AGENTS.md, docs/RETENTION.md, shop-bot/README.md. RFQ inbound не восстанавливать.

Области:
- D: backend/app/miniapp/web/app.js (rfqEnabled, requestStatusFilterKeys, bargain/recheck), config_gate.py.
- E: shop-bot/app/services/sync_service.py (catalog_hash / тот же draft_id), shop-bot/tests/test_flow.py (DATABASE_URL, async order delivery).
- F: retention_policy.py, retention_service.py, ops_status_service (/health/details), scripts/block_f_preflight.py, docker-compose RETENTION_DRY_RUN pin.

Чеклист ревью:
1. Безопасность: live retention невозможен на web/worker даже при RETENTION_DRY_RUN=false в общем .env; нет утечки секретов в /health/details.
2. Корректность: смена цены в price_list_items без смены draft_id снова попадает на витрину; фоновая доставка заказов shop-bot не читает чужую БД.
3. Продукт: при supplier_rfq_enabled=false нет тупиковых экранов RFQ; статусы bargaining/recheck скрыты в фильтрах miniapp.
4. Тесты: pytest backend test_ops_ready, test_compose_topology, test_miniapp_*; shop-bot pytest 22 passed — достаточно ли покрытие регрессий D–F.
5. Ops: block_f_preflight.sql совместим с Postgres prod; preflight не даёт ложных issues на SQLite в dev (скрипт только для prod/staging).
6. Доки согласованы с кодом (RETENTION, OPTIMIZATION_REMAINING, СЕРВИСЫ).

Формат ответа: P0/P1/P2 findings с файлом и строкой; что ок отдельным списком; merge-ready да/нет.
```

---

## Вне скоупа D–E–F

- Восстановление supplier RFQ DM и `messages_out` ask/bargain/recheck.
- Объединение БД backend и parser.
- Крупный рефактор `client-bot` UI (кроме каталога под API).
- Авто-включение Jev `AUTO_BIND` для заявок без shadow-гейта.