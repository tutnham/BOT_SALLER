# Промпт: что осталось после оптимизации (фазы 1–7)

Используй как ТЗ для следующей сессии агента. Базовый план: `docs/OPTIMIZATION_PROMPT.md`. Alembic backend head: `0045_request_ai_decisions`. Parser head: `0014_drop_parser_ai_results`. Детальный промт D–F: **`docs/OPTIMIZATION_BLOCKS_DEF_PROMPT.md`**.

## Статус блоков

| Блок | Приоритет | Статус |
|------|-----------|--------|
| **A** — backend pytest без RFQ | P0 | **Закрыт** (0 failed, допустимы `skip` `rfq_removed`) |
| **B** — parser `/posts`, dead code, `parser_ai_results` | P1 | **Закрыт** |
| **C** — Jev Choice+Noul, `request_ai_decisions` | P1 | **Закрыт** |
| **D** — хвост RFQ в miniapp/UI | P2 | **Закрыт** (вариант A: флаг `supplier_rfq_enabled` остаётся в API; D.4 group ingest не делали) |
| **E** — shop-bot / витрина | P1 | **Закрыт** в репо (`shop-bot` pytest 22 passed, ruff OK; стенд Coolify — вручную) |
| **F** — ops после стабильности | P3 | **Подготовка** (чеклисты в `RETENTION.md`; prod `RETENTION_DRY_RUN=false` только после ≥7 дней и явного «да») |

## Контекст сделанного

- Индексы `0043_hot_indexes`, кэш `approved_price_list_cache`, N+1 в channel/daily/report, ретеншн драфтов/`job_runs`, дедуп пересборки approved-драфта.
- RFQ: сервисы/классификатор поставщика удалены, `recheck-due` снят, таблицы `supplier_rfq_*` drop в `0044`, модели ORM убраны.
- Shop-bot: `row_hash`, `catalog_hash` early-exit, family SQL, фоновая доставка заказов; parser: batch claim, UNION `/posts`, drop `parser_ai_results`.
- Jev SKU заявок: Noul + Choice, `request_ai_decisions`, shadow report.
- Miniapp (D): `rfqEnabled()` только из `flags.supplier_rfq_enabled`; фильтры заявок без RFQ-статусов; экран pending — `rfq_disabled`.
- `docker-compose`: `backend-scheduler` с `SCHEDULER_ENABLED=true`.
- Доки: `RETENTION.md`, `JEV_RUNBOOK.md`, `PRICE_PUBLICATION_RUNBOOK.md`, `OBSERVABILITY.md`.

## Обязательная приёмка перед продом

1. **Тесты backend:** `cd backend && python -m pytest -q` → **0 failed** (допустимы `skip` с `rfq_removed`).
2. **Тесты shop-bot:** `cd shop-bot && python -m pytest -q`.
3. **Миграции:** `alembic upgrade head` на staging Supabase до **`0045_request_ai_decisions`**; parser до **`0014_drop_parser_ai_results`**.
4. **Coolify:** cron только в одном месте — `backend-scheduler`; web/worker с `SCHEDULER_ENABLED=false`, `SCHEDULER_EXPECTED=true` как в compose.

---

## Блок A — зелёные тесты — **закрыт**

См. коммит закрытия A–C. Кластеры прайс/cache/webhook/miniapp приведены к runtime без RFQ inbound.

---

## Блок B — parser — **закрыт**

UNION `/posts`, удалён мёртвый код, миграция drop `parser_ai_results`.

---

## Блок C — Jev SKU-binding — **закрыт**

`request_ai_decisions`, `request_sku_jev_service`, truth-table тесты, `jev_shadow_report` по заявкам.

---

## Блок D — продуктовый хвост RFQ — **закрыт**

- **`backend/app/miniapp/web/app.js`:** `rfqEnabled()` без эвристики `nav.pending`; фильтр статусов заявок без `awaiting_answers` / `bargaining` / `needs_recheck` при выключенном RFQ; `bargain`/`recheck` → `rfq_disabled`.
- **`labels.py` / API:** вариант A — `supplier_rfq_enabled` в `GET /me` (prod **false**).
- **Supplier group ingest (D.4):** не реализовывать без отдельного запроса владельца.

---

## Блок E — shop-bot / витрина — **закрыт в репозитории**

- pytest + ruff зелёные; исправлен `sync_catalog` (изменение цены в том же `draft_id` снова применяется по `catalog_hash`).
- Тесты фоновой доставки заказов: единый `DATABASE_URL` в фикстуре + ожидание async-доставки.

**Стендовый чеклист (оператор, Coolify):**

1. Каталог: `family` в query → карточка (цвет, память, sim).
2. Заказ → карточка в `SHOP_STAFF_CHAT_ID`; повтор `idempotency_key` не дублирует.
3. Повторный sync того же драфта без смены хеша → `applied: 0`.
4. Изменение `our_price` в прайсе → витрина обновилась после sync.
5. `GET /ready` shop-bot — 200.

---

## Блок F — ops после недели стабильности — **только подготовка**

Жёсткое условие prod: **≥7 дней** без инцидентов по ценам / outbox / `/ready` и явное «да» в чате.

1. Staging/prod: `alembic upgrade head` (0045 / 0014), если ещё не накатано.
2. `RETENTION_DRY_RUN=false` **только на `backend-scheduler`** — см. `docs/RETENTION.md`.
3. `parse_cache` kind `supplier_reply`: **новых writer нет** после RFQ; retention чистит только исторические строки.
4. Coolify: scheduler matrix как в compose / `СЕРВИСЫ.md`.
5. Observability: `GET /ready`, `/metrics`, `jev_shadow_report` (auto-bind не включать без гейта).

---

## Команды для агента (если осталось только F в prod)

```
Прочитай docs/RETENTION.md и docs/OBSERVABILITY.md.
Проверь dry-run retention в admin_audit_log, согласуй с владельцем включение RETENTION_DRY_RUN=false.
Не push и не менять prod env без явного запроса.
```