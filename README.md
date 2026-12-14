# BOT_SALLER

Боты-агенты для сбора, обработки и выдачи информации по закупкам (Zakupki-Bot + tg-channel-parser).

## Репозиторий

| Путь | Сервис |
|---|---|
| `backend/` | Telegram Bot API, webhook, morning-price, Supabase |
| `tg-channel-parser/` | MTProto parser, internal API, Postgres `tg_parser` |
| `shop-bot/` + `client-bot/` | Витрина: отдельный бот, мини-апп, таблицы `shop_*` |

## Документация

- **`СЕРВИСЫ.md`** — production Coolify/VPS, env, deploy parser
- **`PHASE4_SETUP.md`** — morning-price, parser env, чеклист
- **`docs/STAFF_EPHEMERAL_PRICES.md`** — последующие цены поставщиков только персоналу в группе (Telegram ephemeral)
- **`docs/MINIAPP_EXPERIMENT.md`** — эксперимент, не основной продукт: Telegram Mini App поверх существующих сервисов (`MINIAPP_ENABLED=false` по умолчанию)
- **`TG_CHANNEL_PARSER_DOCUMENTATION.md`** — спека parser
- **`shop-bot/README.md`** — витрина и мини-апп, контракт Coolify
- **`Техническая документация  бот для закупок.md`** — спека backend
- **`CLAUDE.md`** / **`AGENTS.md`** — правила для агентов
- **`docs/archive/`** — история (n8n migration, workflow JSON)

## Production (кратко)

- Backend: Coolify app `bot-saller`, Supabase Session pooler IPv4
- Parser: отдельный Coolify Compose stack, **без публичного API**
- Связь: `PARSER_API_URL` + `PARSER_API_TOKEN` (порт **8000**)
- Схема backend: Alembic head `0037_client_group_messages` (`0028_price_publication` — публикация клиентской цены, `0029` — токены Jev, `0032`…`0035` — ключ SKU, происхождение черновика, `channel_sku_prices`, реестр каналов публикации, `0036` — inbox ботов поставщиков, `0037` — транскрипт клиентских групп, нужен только эксперименту `docs/MINIAPP_EXPERIMENT.md`). Parser: head `0010_supplier_bot_feed` (предыдущий `0009_supplier_bot_pilot`), процесс `tg-runtime` (listener + worker + heartbeat) и внутренний `tg-parser-api:8000`.
- Supplier-bot: `command_pilot` выключен (`SUPPLIER_BOT_PILOT_ENABLED=false`). Пассивная лента `broadcast_feed` тоже выключена (`SUPPLIER_BOT_FEED_ENABLED=false`), пока нет согласия и паспорта. Backend inbox (миграция `0036`) выключен флагами `SUPPLIER_BOT_INGEST_ENABLED`, `SUPPLIER_BOT_AUTO_PUBLISH_ENABLED`, `SUPPLIER_BOT_BUSINESS_CHANNEL_ENABLED`, `SUPPLIER_BOT_CLICKS_ENABLED`. Кандидат `@vsegopomnogu_bot` без consent (OPS-021). Runbook: `docs/SUPPLIER_BOT_FEED_RUNBOOK.md`. Полный `pytest` backend красный только на известном базовом составе (TEST-005/006/012/013, регрессий нет). Parser: `uv run pytest -q` из `tg-channel-parser/` — зелёный (156 passed). Ручной supplier `/price` остаётся fallback.
- Webhook идемпотентен: `update_log` пишется до обработки. Повтор Telegram не дублирует действие. В sync-режиме упавшее обновление снимает отметку и попадает в `webhook_inbox` на повтор, затем в DLQ. Целевой prod-режим — `WEBHOOK_ASYNC_ENABLED=true`.
- Быстрые проверки без Postgres: из `backend/` — `uv run pytest tests/test_config.py tests/test_migration_head_contract.py tests/test_jev_policy.py tests/test_jev_classify_unit.py tests/test_jev_client.py tests/test_jev_shadow_eval.py -q`. Полный `pytest` требует `DATABASE_URL` и Postgres. Parser: `uv run pytest -q` из `tg-channel-parser/`.

## Режим без лички с поставщиками (по умолчанию)

С поставщиками больше не общаются в личке: `SUPPLIER_RFQ_ENABLED=false` (значение по умолчанию). Бот не пишет поставщикам в ЛС и Business; `/bargain`, `/recheck`, «Повторить рассылку» отвечают `rfq_disabled`, входящие от поставщиков игнорируются. Цена клиенту берётся только из последнего утверждённого прайса каналов (`tg-channel-parser` → утренний прайс → утверждение владельцем). Промах поиска цены получает причину (`no_approved_price_list`, `price_list_stale`, `sku_not_in_price_list`, `sku_no_purchase_source`, `sku_unparsable`), счётчик за день и алерт операторам. Пустой утренний прайс и частичная потеря строк на наценках (`PRICE_DROP_ALERT_RATIO`) тоже алертятся — тихих отказов нет. Откат к прежнему режиму: `SUPPLIER_RFQ_ENABLED=true`.

## Owner `/menu` (ЛС бота)

Владелец: внизу одна кнопка «Меню». На экране шесть кнопок: сначала ежедневные, потом редкие.

- **Заявки** — список и карточки; в режиме без RFQ карточка: «Проверить парсер», «Найти цену в прайсе», «Зафиксировать сделку»
- **Новые чаты** — классификация после добавления бота в группу
- **Прайс** — сверху «Утвердить актуальный», «▶ Запустить прайс», «Собранные цены»; ниже «Каналы прайсов», «Публикация прайса», «Парсер», «Боты поставщиков». «Собранные цены» открывает последний утверждённый прайс деревом кнопок (категория, поколение, модель, память, цвет, страна и клиентская цена). Прайс старше 26 часов не показывается. Сообщение на утверждение — последний черновик и только изменившиеся позиции; публикация по-прежнему всего прайса.
- **Отчёты** — хаб: за день / за неделю / Закупки (`/purchase_report today|week|YYYY-MM-DD|batch N`)
- **Люди** — клиентские беседы (группы для `/ask`); поставщики (в режиме без RFQ карточка показывает только канал прайса и категории); сотрудники (имя + Telegram ID из @userinfobot или forward, вкл/выкл)
- **Настройки** — наценки (фиксированная сумма) и ошибки системы (DLQ inbox/outbox). **Business** видна только при `SUPPLIER_RFQ_ENABLED=true`
- **Каналы прайсов** (внутри «Прайс») — интеграция с tg-channel-parser: статусы ✅/⏳/❌/🗑, формат ID `-100…`, кнопка «Восстановить» для мягко удалённых; привязка к поставщику только для `is_active` и `status=active`

Jev (TypeSafe) — отдельный классификатор ответов поставщика, не замена `LLM_PROVIDER`. По умолчанию выключен. Включение и откат: `docs/JEV_RUNBOOK.md`. Kill switch: `JEV_ENABLED=false` и перезапуск. В режиме без RFQ классификация ответов поставщика не используется.

Клиентская цена из утверждённого прайса уходит по точному совпадению SKU, когда `PRICE_LIST_INSTANT_ANSWER_ENABLED=true` (в коде по умолчанию `false`, в `.env.example` `true`). `false` отключает эту публикацию и при выключенном RFQ. Отправка идёт через `first_price_publication_service` в `telegram_outbox`, ровно один раз. При `CLIENT_PRICE_INLINE_DELIVERY=true` (значение по умолчанию) процесс web сам забирает очередь и пишет heartbeat `worker`. Отдельный `backend-worker` (`python -m app.workers.main`) нужен, когда inline-доставка выключена или включён `WEBHOOK_ASYNC_ENABLED`. Поведение и откат: `docs/PRICE_PUBLICATION_RUNBOOK.md`. Последующие цены поставщиков в группе заказчика видят только сотрудники и владельцы (Telegram Ephemeral Messages; бот — админ группы): `docs/STAFF_EPHEMERAL_PRICES.md`.

Многострочный `/ask` (2+ непустых строк) создаёт пакет `request_batches` с превью; неопубликованные заявки пакета получают «Найти цену в прайсе». Однострочный `/ask` ищет цену в прайсе сразу. Агрегация прайса — максимальная закупка по SKU за день. Сотрудник в «Собранных ценах» видит, у кого дешевле; клиенту уходит только цена с наценкой. Кнопка «Проверить парсер» на карточке заявки отправляет заказчику самую дорогую сегодняшнюю цену парсера с наценкой и в чат с ботом пишет, если есть дешевле и у кого.

Подробнее: `Техническая документация  бот для закупок.md` (§11.1).

## Owner purge (ЛС бота)

| Команда | Назначение |
|---|---|
| `/purge_request {id}` | Hard-delete заявки и детей (подтверждение кнопкой) |
| `/purge_old {days} [--confirm]` | Batch-очистка cancelled/closed (dry-run по умолчанию) |

Сотрудник `/cancel` только меняет статус; полное удаление — только владелец. Подробнее: §11.2 в технической документации.
