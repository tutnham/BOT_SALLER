# Технический промт: ускорение проекта Zakupki-Bot

> Документ-задание для агента-исполнителя. Основан на полном аудите кодовой базы (декабрь 2026).
> Порядок фаз строгий. Каждая фаза — отдельный коммит(ы), каждая проверяется до перехода к следующей.
>
> **Статус (декабрь 2026):** фазы 1–4 и большая часть 3/5/7 внедрены в код; см. коммит оптимизации и **`docs/OPTIMIZATION_REMAINING.md`** (остаток работ и приёмка тестов).

---

## Контекст и цели

Проект: `backend/` (FastAPI Telegram-бот закупок), `tg-channel-parser/` (MTProto-парсер каналов),
`shop-bot/` (витрина), `client-bot/` (React mini-app). Прод на Coolify, PostgreSQL.

Проблема: растут задержки, копятся данные, ~6000 строк мёртвого RFQ-кода, горячие запросы
сканируют таблицы без индексов, синхрон прайса переписывает всю таблицу каждые 30 минут.

Цели:
1. Один живой прайс вместо бесконечной истории драфтов.
2. Удалить supplier-RFQ полностью (фича выключена навсегда).
3. Jev перенаправить на реально полезную задачу: привязка клиентских заявок к SKU прайса.
4. Товары классифицированы по атрибутам, поиск по индексам, а не перебором JSONB в Python.
5. Убрать N+1, полно-табличные сканы, блокирующие вызовы в async-хендлерах.

Жёсткие ограничения (из AGENTS.md, не нарушать):
- Деньги — только `Decimal`, никогда `float`.
- LLM-выход проходит Pydantic-валидацию до записи в бизнес-таблицы.
- `backend/` и `tg-channel-parser/` — раздельные сервисы, БД не объединять.
- `client-bot/src/components/liquid-glass/` — вендорный UI, не трогать.
- Idempotency: любой webhook/cron проверяет `update_log`/`parser_tasks` перед обработкой.
- Никаких «тихих» падений: пустой результат джоба → алерт с reason code.

Что НЕ делаем:
- Не трогаем always-on поток: парсинг ценовых каналов → morning price → approved price list →
  публикация клиентской цены (`price_service.build_morning_price`, `first_price_publication_service`,
  `best_quote_service`, `daily_sku_price_service`, outbox).
- Не удаляем таблицу `quotes` и `QuoteSource` — их использует публикация цен.
- Не удаляем supplier-BOT ingest (`supplier_bot_*`) — он работает независимо от RFQ.
- Не переписываем клиентский мини-апп; в `client-bot/` — только точечные правки загрузки каталога.
- Не делаем спекулятивных абстракций «на будущее».

---

## Фаза 1. Индексы и горячие запросы (быстрая победа, нулевой риск логики)

### 1.1 Алеmbic-миграция backend: добавить индексы

Факты аудита — индексы ОТСУТСТВУЮТ на горячих колонках:

| Таблица | Колонки | Где используется |
|---|---|---|
| `requests` | `status`, `canonical_sku_key`, `created_at`, `group_chat_id` | `first_price_publication_service.py:342-355` — полный скан по status/sku/price_state |
| `price_list_drafts` | `status`, `approved_at DESC` | `price_service.py:1052-1058, 2634-2638` — горячий ORDER BY при поиске approved-драфта |
| `parsed_items` | `sku_key` | поиск позиций |
| `quotes` | `supplier_id` | есть только composite unique `(request_id, supplier_id)` |
| `daily_sku_prices` | `supplier_id` | агрегации |
| `telegram_outbox` | `request_id`, `chat_id` | ретраи/дедуп |
| `job_runs` | `job_name`, `started_at` | диагностика джобов |
| `admin_audit_log` | `created_at`, `actor_id` | сейчас без индексов вовсе |

Составной индекс для публикации первой цены: `(status, canonical_sku_key, price_state)` на `requests`
(свериться с реальным WHERE в `first_price_publication_service.py` и построить по фактическому предикату).

### 1.2 Убить N+1 и сканы

- `batch_callbacks.py:161-165` — цикл вызывает `lookup_approved_price_list` на КАЖДУЮ заявку,
  каждый вызов перечитывает весь драфт с двумя JSONB. Исправление: загрузить approved-драфт
  ОДИН раз на батч, передать в цикл (или кэш из 1.3).
- `price_service.lookup_approved_price_list` (1040-1136) — после выбора драфта перебирает весь
  JSONB `items` в Python на каждый lookup. Исправление: искать позицию SQL-запросом по
  `price_list_items` (unique `(draft_id, ..., sku_key)` уже есть) либо через кэш (1.3).
- `first_price_publication_service.py:340-370` — `select(Request)` без LIMIT по неиндексированным
  колонкам. Исправление: LIMIT + пагинация батчами + индексы из 1.1.
- `channel_sku_price_service.py:110-175` — построчный `INSERT ... ON CONFLICT` в Python-цикле,
  затем загрузка всех дневных строк в ORM. Исправление: один bulk `executemany`/`insert().values([...]).on_conflict`,
  инвалидация — UPDATE-запросом, а не ORM-загрузкой.
- `daily_sku_price_service.py:160-164` — три последовательных `session.get` (Quote→Request→Supplier)
  на каждое событие котировки. Исправление: один join-запрос.
- `jobs.py:72-75` — `session.get(MarkupRule)` в цикле → загрузить все правила одним SELECT.
- `report_service.py:116-170` — 8 последовательных COUNT/AVG → один query с несколькими
  агрегатами (FILTER WHERE), ReportCache оставить.

### 1.3 In-process кэш approved-прайса

- Кэш в памяти процесса: `{draft_id, {sku_key: позиция}}`, грузится лениво при первом lookup,
  инвалидируется при `approve_price_draft` / `build_morning_price` (bump версии через `AppSetting`
  или проверка `MAX(approved_at)` раз в N секунд — выбрать простейшее, без Redis).
- Кэш read-only; при любом сомнении — fallback на SQL. Размер ограничен числом SKU (тысячи), память безопасна.

Проверка фазы 1: `EXPLAIN ANALYZE` на горячих запросах до/после; прогон backend-тестов;
время `lookup_approved_price_list` на батче из 20 заявок падает на порядок.

---

## Фаза 2. Один живой прайс, ретеншн истории

### 2.1 Ретеншн (минимальное изменение, без ломки схемы)

Факты: каждый morning-price создаёт НОВЫЙ `price_list_drafts` (полный JSONB `items`) + N строк
`price_list_items`; старые pending только помечаются `superseded` (`price_service.py:2442-2451`)
и никогда не удаляются. `retention_service.py` чистит лишь `webhook_inbox/telegram_outbox/parse_cache`.

Исправление — расширить `retention_service` (ночной cron `30 3 * * *` уже есть):
- Удалять `price_list_drafts` в статусах `superseded`/`rejected` старше `PRICE_DRAFT_RETENTION_DAYS`
  (по умолчанию 7) вместе с их `price_list_items` (каскад).
- Удалять `raw_prices` + `parsed_items` старше того же срока (контент уже сконсумирован прайсом).
- Оставлять ВСЕГДА: последний approved-драфт (независимо от возраста) + последнюю историю на 7 дней.
- Алерт оператору, если удаление не удалось (никаких тихих падений).

### 2.2 Дедупликация пересборки

Факт: `supplier_bot_sync` (11:10) может пересобрать дневной драфт повторно (`jobs.py:279-285`);
дедуп по fingerprint работает только среди `pending` (`price_service.py:1502-1531`).
Исправление: при пересборке того же дня — UPDATE существующего approved-драфта/его items
(или supersede + немедленное удаление старого), а не плодить дубли.

### 2.3 Товарная классификация вместо JSONB-перебора

Факты: `price_list_items` уже имеет `family/generation` + индекс `ix_price_list_items_tree`;
`catalog_service.classify_path:268` и `product_normalizer.extract_product_attrs:580` существуют.
Пробел: в `shop-bot` variants/price ищутся линейным сканом JSONB (`orders.py:106-113`),
каталог плоский, `family` не индексирован.

Исправление:
- `shop_products`: индекс на `family`; columns `family/generation/variant/storage` — уже есть,
  использовать их в SQL-фильтрах (см. фазу 4), не в Python.
- Поиск цены варианта в заказе: вместо скана JSONB `variants` — dict-индекс `{sku_key: variant}`,
  собираемый один раз при загрузке товара (товаров в заказе мало — кэш на запрос).

Проверка фазы 2: после ночного ретеншна в БД ≤ 8 драфтов; размер `price_list_drafts`+`items`
стабилен день ото дня; тесты ретеншна покрывают «последний approved не удалён».

---

## Фаза 3. Полное удаление supplier-RFQ

Флаг `SUPPLIER_RFQ_ENABLED=false` — дефолт навсегда (`config.py:112`). Владелец подтвердил:
поставщикам сообщения больше не пишутся. Удаляем код, а не флаг.

### 3.1 Удалить сервисы (backend/app/services/)

`bargain_service.py` (102), `recheck_service.py` (176), `supplier_delivery.py` (114),
`supplier_rfq_batch_service.py` (181), `supplier_batch_service.py` (230),
`reply_binding_service.py` (791), `supplier_bind_session_service.py` (554),
`supplier_bind_prompt_service.py` (314), `supplier_review_service.py` (176),
`supplier_correction_service.py` (93), `candidate_loader_service.py` (269),
`application/manual_bind.py` (91), `application/supplier_rebind.py` (106), `application/binding.py` (30).

### 3.2 Удалить/почистить хендлеры

- `handlers/supplier_messages.py` (870) — целиком.
- `handlers/employee_commands.py` — команды `/bargain`, `/recheck`: regexes (79-86),
  `_run_bargain` (164), `_run_recheck` (253), все gate-ветки (328, 460, 500, 1090), dispatch (991-1002).
- `handlers/employee_home.py` — кнопки `req_recheck`/`req_bargain` (362-368), `run_request_recheck` (929),
  `start_bargain` (1098), gates (184, 259, 522, 813, 936).
- `handlers/request_status_callbacks.py` (155, 265), `handlers/owner_commands.py` (674, 693),
  `handlers/batch_callbacks.py` (145).
- `handlers/business_events.py` (442) — удалить RFQ-ветку (`:404-405`), СОХРАНИТЬ
  `maybe_ingest_business_message` (supplier-bot ingest, always-on).
- `telegram/webhook_router.py` — supplier DM/group inbound gates (258-274), `sup:` callbacks (472-479):
  supplier-вход больше не обрабатывается; оставить только бизнес-ingest.
- `request_service.py:265-308` — убрать DM-рассылку поставщикам (`deliver(kind=ask)`),
  rfq_off-ветки (336, 342); `batch_request_service.py:375` — убрать `send_grouped_rfq_for_batch`.
- `routing_service.py` (271) — удалить `resolve_target`/`resolve_supplier_by_chat`;
  СОХРАНИТЬ `chat_role` (используют webhook_router и admin_service).
- `outbox_service.py` — RFQ-логику (70, 177, 264-266).

### 3.3 Мини-апп (backend/app/miniapp/)

`principal.py:98` (`require_rfq`), `config_gate.py:18`, `labels.py:363`,
`routes/requests.py` (90, 598, 749), `routes/inbox.py` (45-139 — вся RFQ-review-очередь).

### 3.4 Шаблоны, конфиг, cron, модели

- `templates/messages_ru.py` — удалить ключи: `bargain`, `recheck`, `rfq_disabled`,
  `batch_ask_supplier`, `supplier_need_reply`, `supplier_bind_*`, `ask_no_suppliers`,
  `ask_delivery_zero`, `alert_unbound_supplier_message`. Ключ `ask` (help-текст) оставить.
- `config.py` — удалить `supplier_rfq_enabled` и все `bargain_*/recheck_*/supplier_bind_*` настройки;
  `.env.example` синхронно. 47 ссылок на флаг по коду — все исчезнут вместе с кодом.
- `scheduler.py:65-66` — cron `recheck-due`; `jobs.py:92-97` — `run_recheck_due`.
- Модели `supplier_rfq_batches`/`supplier_rfq_items` (`models.py:886-938`) — дропнуть
  Alembic-миграцией (отдельная миграция, drop table). Таблицы `quotes`, `messages_out/in`,
  `suppliers` — ОСТАВИТЬ (аудит и публикация цен).
- `MessageKind.ask/bargain/recheck` — сократить enum, миграция не нужна (text-колонка),
  но старые строки в `messages_out` не трогать.

### 3.5 Тесты

Удалить ~25 RFQ-тестовых файлов (полный список в аудите): `test_bargain_*`, `test_recheck_*`,
`test_supplier_delivery`, `test_supplier_reply_binding` (1014 строк), `test_supplier_bind*`,
`test_supplier_rfq_*`, `test_webhook_supplier`, `test_miniapp_flags_rfq`, `test_binding_decision_table` и др.
`conftest.py:37` — убрать глобальный `supplier_rfq_enabled=true`.

### 3.6 Лесенка отката (обязательно до мержа)

1. Быстрый уровень: `SUPPLIER_RFQ_ENABLED=false` уже выключен на проде — удаление кода
   ничего не меняет в рантайме; откат = revert-коммит + Redeploy.
2. Миграция drop-table — последней, после недели стабильной работы без RFQ-кода
   (таблицы пусты при флаге false; риск потери данных нулевой, но порядок такой).

Проверка фазы 3: `grep -ri "supplier_rfq_enabled\|/bargain\|/recheck" backend/` пуст
(кроме CHANGELOG/доков); backend-тесты зелёные; `/help` и always-on ценовой поток работают.

---

## Фаза 4. Витрина (shop-bot) — задержки и память

### 4.1 Каталог

Факты: `GET /api/catalog` грузит ВСЕ активные товары без LIMIT (`routes.py:102-110`),
фильтр `family` применяется в Python (111-113); клиент перечитывает весь каталог на каждый
`catalogReload` и фильтрует на фронте (`App.tsx:308-329`, `api.ts:41-44` игнорирует параметр family).

Исправление:
- Фильтр `family` — в SQL WHERE (индекс из фазы 2.3); клиент шлёт family на сервер,
  сервер возвращает только нужную категорию.
- Ответ — только поля, нужные UI (убрать тяжёлые JSONB из сериализации, где не используются).
- `retry_undelivered_orders` (`order_flow.py:130-145`): OR-скан без индекса + `session.get`
  на каждый заказ → частичный индекс
  `ON shop_orders(id) WHERE staff_message_id IS NULL OR customer_message_id IS NULL`
  и один SELECT вместо N+1.

### 4.2 Синхрон прайса — дифференциальный вместо полного переписывания

Факты: каждые 30 мин `sync_catalog` читает все `price_list_items`, хешит весь каталог
(`sync_service.py:65-73`); при изменении `apply_draft` грузит ВСЮ таблицу `shop_products`
без WHERE (134) и переписывает каждое поле каждой строки (150-171); O(drafts × rows)
цикл наследования картинок (159-165); деактивация — ещё один полный проход (172-178);
`notify_missing_photos` снова грузит все строки и фильтрует в Python (196-208).

Исправление:
- Per-row hash: хранить `row_hash` на `shop_products`; при синке сравнивать hash строки
  драфта с хранимым — UPDATE только изменённых, INSERT только новых, деактивация — одним
  UPDATE ... WHERE sku NOT IN (активные) без загрузки ORM-объектов.
- Наследование картинок — один pass по dict {sku: row}, не вложенный цикл.
- Если draft_id не изменился и hash каталога прежний — выход ДО чтения строк (уже частично есть; убедиться).

### 4.3 Async-гигиена

- `routes.py:207-214` — `path.write_bytes` и Telegram getFile в async-хендлере media:
  файловый I/O через `asyncio.to_thread`; `_media_path` mkdir/is_file (182-190) — туда же.
- `main.py:111-122` — sync `Path.is_file`/`resolve` на каждый SPA-запрос: закэшировать
  результат проверки статических путей (путь неизменен между деплоями).
- `telegram/client.py:24-33,97-105` — создание/закрытие `AsyncClient` на каждый запрос,
  если не инжектирован общий: сделать singleton-клиент на приложение (lifespan).
- `order_flow.py:246-253` — два Bot API send inline в обработке заказа: вынести отправку
  в фоновую задачу (asyncio.create_task) или локальный outbox; ответ клиенту не ждёт Telegram.
- `rate_limit.py:9-20` — dict `_hits` не эвакуирует старые tg_id глобально: периодическая
  чистка ключей старше окна (раз в N запросов или фоновый таск).

Проверка фазы 4: замер `GET /api/catalog?family=X` до/после (цель: <100 мс на проде при
тысячах SKU); синк прайса без изменений пишет 0 строк; память shop-bot стабильна 24 ч.

---

## Фаза 5. tg-channel-parser — цикл воркера и /posts

- `task_worker.py:41-130` — 4 последовательных claim-запроса по LIMIT 1 каждый, интервал 2 с.
  Исправление: один claim-запрос с `ORDER BY priority, scheduled_at LIMIT batch` (batch=5-10),
  обработка батча; 4 почти дублирующих блока схлопнуть в один параметризованный.
- `task_worker.py:606-616` — `reclaim_stale_processing` и `skip_supplier_price_media_downloads`
  (UPDATE с JOIN) выполняются КАЖДЫЕ 2 с независимо от наличия работы → запускать раз в 30 итераций
  (~1 мин) или по отдельному таймеру.
- `/posts` (`routers/posts.py:85-88`) — `OR (post_date >= :from OR edited_at >= :from)` ломает
  composite-индекс; `edited_at` без индекса. Исправление: UNION ALL двух индексированных веток
  либо индекс на `edited_at` + явный план; `latest=N` режим (58-67) — добавить content_type
  в индекс или отдельный partial index.
- Удалить мёртвое: `realtime.run_realtime` deprecated-shim (61-65), `task_worker.main`
  legacy-shim (636-639), `Dockerfile.worker`/`Dockerfile.listener` (не используются compose —
  свериться с Coolify перед удалением), один из двух backfill (`mtproto/backfill.py` vs
  `channel_backfill.py`) — оставить используемый воркером.
- `parser_ai_results` — таблица без writer'а («forward-compat»): дропнуть миграцией, YAGNI.
- `realtime._reload_loop` (136-156) — пересоздаёт локальный список handlers, из-за чего
  список вызывающего кода (`runtime.py:56/78`) устаревает: мутировать общий список in-place.
  Это потенциальная утечка/рассинхрон — проверить и починить.

Проверка фазы 5: CPU воркера в простое падает (нет UPDATE каждые 2 с); `/posts?from=...`
использует индекс по EXPLAIN; backfill одного канала работает прежним путём.

---

## Фаза 6. Jev — новое применение: привязка клиентских заявок к SKU

### 6.1 Текущее состояние (факт)

Jev (`integrations/jev/`, `jev_supplier_classifier.py` 860 строк, `supplier_ai_decisions`)
используется ТОЛЬКО в RFQ-потоке привязки ответов поставщиков — после фазы 3 весь этот код
удаляется вместе с RFQ. Клиент, конфиг, breaker, decision-store — сохраняем как инфраструктуру.

### 6.2 Новая задача (по гайдлайнам TypeSafe: Jev судит — код решает)

Проблема сегодня: клиентская заявка нормализуется (`normalize_request`, LLM) и матчится
на прайс ТОЧНЫМ sku_key (`canonical_sku.py:328`) либо эвристикой `attrs_match_score`
(`product_normalizer.py:659`). Неточные формулировки клиента («айфон 15 про макс 256»)
не находят цену — заявка уходит в ручной разбор.

Решение — паттерн «select instead of generate»:
1. Python готовит кандидатов: топ-N (≤10) SKU из approved-прайса детерминированным
   скорингом (`attrs_match_score` уже есть) — состояние для Jev.
2. Jev в ОДНОМ батч-запросе на все строки заявки отвечает:
   - Choice: какой кандидат из списка соответствует строке клиента (option names = sku_key,
     критерии описывают различия: объём памяти, поколение, SIM-вариант);
   - Noul (speculative, тем же запросом): «строка вообще является запросом цены на товар
     из списка?» — null-case отдельно, без «none of the above».
3. Код применяет truth-table (пороги стартовые: Noul >0.7 = да, <0.3 = нет, между = ручной разбор):
   - Choice top-probability ≥ `jev_bind_threshold` (0.95) И margin ≥ 0.20 → авто-привязка;
   - иначе → карточка «уточните модель» сотруднику (существующий UX ручного разбора);
   - Noul «не товар» → игнор строки.
4. Shadow mode обязателен первым этапом: `jev_shadow_mode=True`, решения пишутся в
   `supplier_ai_decisions` (переименовать семантику полей не нужно — таблица универсальна),
   на авто-привязку не влияют. Промоушен в auto — только после отчёта
   `scripts/jev_shadow_report.py` на реальных заявках (точность ≥95% на выборке ≥100).

Второе применение (опционально, после первого): классификация постов канала в парсере —
Noul «этот пост является прайс-листом?» вместо rule-based `post_mapper`. НЕ делать в этой итерации.

### 6.3 Гигиена Jev

- Все вопросы/критерии/пороги — в одном модуле (`integrations/jev/prompts.py` уже есть).
- Кэш решений по hash(вход+кандидаты) — существующий `jev_decision_store.lookup_cached_decision`.
- Breaker + fallback на существующий LLM/эвристику — сохранить (`jev_fallback_to_existing_llm=True`).
- Провал API = ошибка, НЕ «нет привязки»: заявка уходит в ручной разбор с алертом.

---

## Фаза 7. Инфраструктура и память (точечно)

- Root `docker-compose.yml`: контейнер `backend-scheduler` с `SCHEDULER_ENABLED=false` —
  выяснить на Coolify, кто реально держит scheduler (env в Coolify, не локальный .env!).
  Если дубль — убрать из локального compose; прод-конфиг не трогать без подтверждения владельца.
- Воркер outbox: poll 1 с — оставить (дешево, `FOR UPDATE SKIP LOCKED` + индекс уже есть).
- `retention_service` после фазы 2 чистит: inbox, outbox, parse_cache (14 д), drafts/items (7 д),
  raw_prices/parsed_items (7 д). Логи джобов `job_runs` — добавить 30 д.
- LLM `parse_cache` — оставить как есть (sha256, работает); убедиться, что kinds
  `supplier_reply`/`classify_supplier_reply` удалены вместе с фазой 3 (записи истекут сами).

---

## Порядок исполнения и приёмка

| Фаза | Риск | Оценка | Приёмка |
|---|---|---|---|
| 1. Индексы + N+1 + кэш lookup | низкий | миграция + ~10 файлов | EXPLAIN до/после, тесты, батч-замер |
| 2. Ретеншн прайсов + дедуп | низкий | retention_service, price_service, jobs | ≤8 драфтов в БД, последний approved жив |
| 3. Удаление RFQ | средний (объём) | −6000 строк, ~25 тестов, миграция drop-table | grep пуст, тесты зелёные, always-on поток цел |
| 4. shop-bot | низкий | routes, sync_service, order_flow, client | catalog <100 мс, синк пишет только diff |
| 5. Парсер | низкий | task_worker, posts router, чистка шимов | CPU idle ниже, EXPLAIN /posts |
| 6. Jev→SKU binding | средний | новый батч-вопрос, truth-table в request_service | shadow-отчёт ≥95% до промоушена |
| 7. Инфра | минимальный | compose, retention job_runs | подтверждение владельца по Coolify |

Каждая фаза: отдельная ветка/коммит, прогон соответствующих тестов ДО и ПОСЛЕ,
для UI (фаза 4) — живая прокликовка на стенде, не только зелёные тесты.
Коммитить экспериментальные проверки без явной команды владельца — запрещено.

Общий ожидаемый эффект: удаление ~6000 строк мёртвого кода и ~5000 строк мёртвых тестов;
горячие запросы из seq-scan в index-scan;Lookup цены O(1) вместо O(весь JSONB);
БД перестаёт расти линейно (прайсы); синк витрины из «переписать всё» в «только diff»;
заявки клиентов матчатся на прайс автоматически через Jev с калиброванной вероятностью.
