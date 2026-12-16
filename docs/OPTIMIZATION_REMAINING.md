# Промпт: что осталось после оптимизации (фазы 1–7)

Используй как ТЗ для следующей сессии агента. Базовый план: `docs/OPTIMIZATION_PROMPT.md`. Alembic backend head: `0045_request_ai_decisions`. Блоки **A–C закрыты** (pytest backend зелёный, parser posts/0014, Jev `request_ai_decisions`). Следующий объём: **`docs/OPTIMIZATION_BLOCKS_DEF_PROMPT.md`** (D, E, F).

## Контекст сделанного

- Индексы `0043_hot_indexes`, кэш `approved_price_list_cache`, N+1 в channel/daily/report, ретеншн драфтов/`job_runs`, дедуп пересборки approved-драфта.
- RFQ: сервисы/классификатор поставщика удалены, `recheck-due` снят, таблицы `supplier_rfq_*` drop в `0044`, модели ORM убраны.
- Shop-bot: `row_hash`, family SQL, фоновая доставка заказов, early-exit синка; parser: batch claim, throttle reclaim/skip, индекс `edited_at`.
- Jev SKU: `request_sku_jev_service` (эвристика `attrs_match_score`, shadow по `JEV_SHADOW_MODE`).
- `docker-compose`: `backend-scheduler` с `SCHEDULER_ENABLED=true`.
- Доки: `RETENTION.md`, `JEV_RUNBOOK.md`, `PRICE_PUBLICATION_RUNBOOK.md`, `OBSERVABILITY.md`.

## Обязательная приёмка перед продом

1. **Тесты backend:** `cd backend && python -m pytest -q` → **0 failed** (допустимы `skip` с `rfq_removed`).
2. **Миграции:** `alembic upgrade head` на staging Supabase до **`0045_request_ai_decisions`**; parser до **`0014_drop_parser_ai_results`**.
3. **Coolify:** cron только в одном месте — `backend-scheduler`; web/worker с `SCHEDULER_ENABLED=false`, `SCHEDULER_EXPECTED=true` как в compose.

---

## Блок A — зелёные тесты (приоритет P0)

Прогони кластеры по отдельности, чини ожидания под **без-RFQ** runtime и `price_list_items`:

| Кластер | Файлы | Типичная причина |
|--------|--------|------------------|
| Прайс / approve | `test_price_draft_workflow.py`, `test_price_approval_buttons.py`, `test_price_delta.py`, `test_channel_price_callbacks.py` | цепочка `price_list_items` + approve/publish |
| Lookup / cache | `test_price_lookup_snapshot_reads.py`, `test_price_list_instant_answer.py` | процессный кэш, изоляция между тестами |
| Webhook ask | `test_webhook_ask.py`, `test_ask_normalize_request.py`, `test_first_price_publication.py` | ожидание `messages_out` RFQ → только прайс/парсер |
| Miniapp | `test_miniapp_group_assignments.py`, `test_miniapp_menus.py`, `test_miniapp_labels_match_bot.py` | флейки БД или изменённые флаги UI |
| Прочее | `test_quote_markup.py`, `test_channel_sku_price_projection.py`, `test_admin_menu.py`, `test_ask_channel_price_offer_confirm.py` | сверить с новым потоком цен |

**Правило:** не восстанавливать RFQ inbound; тесты либо обновить, либо `skip` с причиной `rfq_removed`.

---

## Блок B — фаза 5 parser (не закрыто полностью)

1. **`GET /posts`:** фильтр `from_` по `post_date` **или** `edited_at` — вынести в UNION двух индексированных веток или двух запросов с merge (см. `tg-channel-parser/app/api/routers/posts.py`).
2. **Мёртвый код:** удалить shim `run_realtime`/`task_worker.main`, лишние `Dockerfile.worker`/`Dockerfile.listener`, дубль `mtproto/backfill.py` если не в entrypoint, миграция drop `parser_ai_results` если таблица не используется.
3. **Контракт:** если есть тест head parser — обновить revision.

---

## Блок C — фаза 6 Jev SKU-binding (не закрыто полностью)

Сейчас только эвристика в `request_sku_jev_service.py`.

1. **Провайдер:** один batch Choice (option names = `sku_key`) + Noul «строка — запрос цены из списка?» на топ-N≤10 кандидатов; reuse `jev` client/breaker/decision-store.
2. **Аудит:** таблица `request_ai_decisions` (не `supplier_ai_decisions`) — Alembic + запись в shadow.
3. **Промоушен:** переписать `backend/scripts/jev_shadow_report.py` под заявки; auto только при ≥95% на ≥100 кейсах.
4. **Интеграция:** вызов из `request_service` при пустом `sku_key` с записью shadow-решения.

---

## Блок D — продуктовый хвост RFQ (опционально)

- UI/miniapp: убрать или скрыть навигацию/лейблы, завязанные на `supplier_rfq_enabled` (`labels.py`, `app.js`, кнопки employee_home).
- `config.py`: `supplier_rfq_enabled` и `supplier_bind_*` — удалить или оставить только для read-only флагов в API (согласовать с miniapp).
- **Supplier group ingest:** если нужны котировки из групп поставщиков без RFQ — отдельный узкий ingest (regex + `quote_service`), не восстанавливать полный `supplier_messages`.

---

## Блок E — shop-bot / витрина

- Прогнать `shop-bot` tests после фоновой доставки.
- На стенде: прокликать каталог с `family` в query, заказ, повторный sync без чтения items (early-exit).

---

## Блок F — ops после недели стабильности

- Миграция `0044` уже в head; в проде убедиться, что backup не нужен для `supplier_rfq_*`.
- `RETENTION_DRY_RUN=false` по `docs/RETENTION.md`.
- Сверить `parse_cache` kinds `supplier_reply` — почистит retention после отсутствия RFQ.

---

## Команды для агента

```
Прочитай docs/OPTIMIZATION_PROMPT.md и docs/OPTIMIZATION_REMAINING.md.
Сначала блок A: pytest -q, исправь все FAIL без возврата RFQ.
Затем блоки B–C по порядку; каждый блок — отдельный коммит по команде владельца.
Не push без явного запроса.
```