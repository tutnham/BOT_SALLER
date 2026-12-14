# Phase 4 — что добавить в проект

После Phase 4 утренний прайс работает только если заполнены переменные окружения и данные в БД. Код уже есть — нужен конфиг и операционные данные.

---

## 1. Добавить в `.env` (корень репозитория)

Скопируй из `.env.example` или допиши вручную:

```env
# Куда слать черновик прайса на approve/reject (CSV, предпочтительно)
PRICE_APPROVAL_CHAT_IDS=
# Legacy: один chat_id, если CHAT_IDS пустой
PRICE_APPROVAL_CHAT_ID=

# Куда публиковать прайс после /approve_price (несколько chat_id через запятую)
# Fallback: при первом обращении эти ID переносятся в таблицу price_publish_channels,
# дальше список живёт в боте (меню → «Публикация прайса») без рестарта.
PRICE_PUBLISH_CHAT_IDS=

# Флаги прайс-каналов (по умолчанию выключены, кроме ручной наценки)
MANUAL_PRICE_USE_MARKUP=true
CHANNEL_SKU_PRICE_PROJECTION_ENABLED=false
CHANNEL_PRICE_OFFER_ENABLED=false
CHANNEL_PRICE_MAX_AGE_MINUTES=1440
PRICE_PUBLISH_VIA_OUTBOX=false

# Наценка по умолчанию (₽), если у правила нет markup_fixed
DEFAULT_MARKUP=500

# Таймаут HTTP к сервису-парсеру (секунды)
PARSER_TIMEOUT_SECONDS=15

# URL и токен API парсера каналов (Docker-сеть Coolify или UUID-hostname — см. СЕРВИСЫ.md)
PARSER_API_URL=http://tg-parser-api:8000
PARSER_API_TOKEN=

# LLM (backend Coolify). Не LLM_PROVIDER=deepseek — см. СЕРВИСЫ.md § LLM
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
LLM_API_KEY=
```

Порядок чатов approve: `PRICE_APPROVAL_CHAT_IDS` → иначе `PRICE_APPROVAL_CHAT_ID` → иначе `ADMIN_ALERT_CHAT_ID`. Дополнительно draft уходит в ЛС всех `owners` с `dm_ok=true`.

---

## 2. Что значат поля

| Переменная | Зачем |
|---|---|
| `PRICE_APPROVAL_CHAT_IDS` | CSV chat_id, куда бот шлёт черновик (`/approve_price`, `/reject_price`) |
| `PRICE_APPROVAL_CHAT_ID` | Legacy: один chat_id, если CSV пустой |
| `PRICE_PUBLISH_CHAT_IDS` | Список chat_id (CSV), куда публикуется утверждённый прайс. Пример: `-100111,-100222`. Канонический список — таблица `price_publish_channels` (меню → «Публикация прайса»); env переносится в неё один раз и служит fallback |
| `MANUAL_PRICE_USE_MARKUP` | `true` — ручная кнопка «▶ Запустить прайс» берёт максимальную закупку между каналами и применяет наценку, как утренний cron. `false` — прежний вид (новейший пост, цена без наценки) |
| `CHANNEL_SKU_PRICE_PROJECTION_ENABLED` | `true` — после сборки прайса наполняется проекция `channel_sku_prices` (цены каналов в канонических ключах заявок) |
| `CHANNEL_PRICE_OFFER_ENABLED` | `true` — по входящей заявке сотруднику уходит карточка «цена из прайс-канала». Клиенту сообщение ставится только после «Отправить клиенту» |
| `CHANNEL_PRICE_MAX_AGE_MINUTES` | Срок жизни цены от даты поста канала (`source_post_date`), не от момента сборки. После него снимок не предлагается и не подтверждается (по умолчанию 1440) |
| `PRICE_PUBLISH_VIA_OUTBOX` | `true` — утверждённый прайс публикуется через `telegram_outbox` (`kind='price_publish'`): ретраи, DLQ, экран очередей. `false` — прямая отправка в момент нажатия |
| `DEFAULT_MARKUP` | Базовая наценка в рублях, если в `markup_rules` нет `markup_fixed` |
| `PARSER_TIMEOUT_SECONDS` | Сколько ждать ответ парсера каналов |
| `PARSER_API_URL` | `http://tg-parser-api:8000` в сети `zakupki-internal`. Не менять после redeploy parser |
| `PARSER_API_TOKEN` | Bearer-токен для `GET /posts` (тот же, что `API_AUTH_TOKEN` у парсера). Пустой → парсер отвечает 401, цен из каналов нет |
| `LLM_PROVIDER` | Только `openai` / `openai_compatible` / `openrouter` / `ollama`. Не `deepseek` |
| `LLM_BASE_URL` | Для DeepSeek: `https://api.deepseek.com` (код дописывает `/chat/completions`) |
| `LLM_MODEL` | Например `deepseek-chat` |
| `LLM_API_KEY` | Ключ провайдера; только Coolify, не git |

Как узнать `chat_id`: добавь бота в нужный чат/канал и посмотри update (или используй бота вроде `@userinfobot` / логи webhook).

---

## 3. Данные в БД (обязательно)

Без этих строк пайплайн отработает «пусто» или без наценки.

### 3.1. Правила наценки — таблица `markup_rules`

Минимум одно активное правило с категорией `*` (fallback). Актуальные фиксированные наценки:

```sql
INSERT INTO markup_rules (category, markup_fixed, markup_min, markup_max, active)
VALUES
  ('iphone_17_pro', 800, NULL, NULL, true),
  ('iphone', 500, NULL, NULL, true),
  ('airpods', 500, NULL, NULL, true),
  ('apple_watch', 500, NULL, NULL, true),
  ('ipad', 500, NULL, NULL, true),
  ('macbook', 800, NULL, NULL, true),
  ('samsung_s26_ultra', 800, NULL, NULL, true),
  ('samsung', 500, NULL, NULL, true),
  ('playstation', 800, NULL, NULL, true),
  ('dyson', 800, NULL, NULL, true),
  ('*', 500, NULL, NULL, true);
```

Логика:
- есть `markup_fixed` → берём его;
- иначе → `DEFAULT_MARKUP`, зажатый в `[markup_min, markup_max]`;
- нет правила категории и нет `*` → SKU в draft не попадает.

### 3.2. Поставщики с каналом цен

**Основной путь (без SQL):** `/menu` → карточка поставщика → **Канал прайса** → выбрать канал из списка парсера (`supplier_price_source`). В БД пишется Telegram `channel_id` (не PK строки парсера). Канал со статусом ⏳ (ещё нет `channel_id` в парсере) привязать нельзя.

**Fallback (ручной SQL, если UI недоступен):**

```sql
UPDATE suppliers
SET
  price_channel_id = <telegram_channel_id>,
  price_channel_username = '@channel_username'
WHERE id = <supplier_id>;
```

`price_channel_id` — numeric id канала Telegram, совпадающий с каналом в **tg-channel-parser** (`purpose='supplier_price_source'`).

### 3.3. Telegram ID поставщика для ЛС

**Штатный путь (без SQL):** `/menu` → «Поставщики» → «➕ Добавить поставщика» → ввести имя → выбрать:
- **Переслать сообщение** — переслать боту любое сообщение от поставщика;
- **Ссылка** — бот даст одноразовую ссылку `https://t.me/<bot>?start=<token>` (TTL 24 ч), поставщик открывает её и нажимает Start;
- **Пропустить** — поставщик создаётся без ЛС, работа только через групповой чат.

Привязать/сменить/отвязать ID можно в любой момент в карточке поставщика: **Привязать личку** / **Сменить личку** / **Отвязать личку**. Отвязка не трогает групповой чат.

Технарь больше не пишет `suppliers.telegram_id` вручную.

Поставщики **без** канала шлют прайс в ЛС боту сообщением, начинающимся с:

- `прайс`
- `#прайс`
- `/price`

---

## 4. Сервис-парсер (отдельный)

Backend **не** читает каналы сам. Нужен развёрнутый `tg-channel-parser` (см. **`СЕРВИСЫ.md`** — Coolify Compose, env, auth, сеть):

1. Stack поднят, `GET /health` parser → `db: ok`
2. `PARSER_API_TOKEN` (backend) = `API_AUTH_TOKEN` (parser)
3. Каналы через `/menu` или `POST /channels` с `purpose='supplier_price_source'`
4. MTProto-аккаунт состоит в каналах; `TELEGRAM_SESSION_STRING` в env parser

В `/menu` → «Каналы прайсов»: ввод `@username` или полного ID `-100…`; статусы ✅/⏳/❌; удалённые — 🗑 и «Восстановить» (повторный `POST /channels` → `pending` до resolve). Привязка к поставщику — только `is_active` и `status=active`. Если канал «исчезает» или вечно ⏳ — чек-лист в **`СЕРВИСЫ.md`** («Диагностика: канал не добавляется»).

Пока parser недоступен — manual DM (`прайс`) работает; channel_post → `degraded`, job HTTP 200.

---

## 10. Coolify: parser stack (кратко)

1. New **Service Stack** → repo `tutnham/BOT_SALLER`, base `tg-channel-parser/`, compose `docker-compose.tg-parser.yml`
2. Env — см. `СЕРВИСЫ.md`; **без domains**
3. `auth_cli` → `TELEGRAM_SESSION_STRING` → redeploy
4. **Connect to Predefined Network** на parser + backend
5. Сеть `zakupki-internal` и `PARSER_API_URL=http://tg-parser-api:8000` (см. `СЕРВИСЫ.md`)
6. Smoke: `tg-channel-parser/scripts/smoke-from-backend.sh`

---

## 5. Webhook и планировщик

Telegram webhook теперь ведёт прямо в backend: `POST /telegram/webhook` защищён `X-Telegram-Bot-Api-Secret-Token`, а ручные вызовы `/jobs/*` продолжают использовать `X-Webhook-Secret`.

Проверь:
- `PUBLIC_BACKEND_URL` указывает на публичный HTTPS backend;
- `WEBHOOK_SECRET` заполнен;
- `TELEGRAM_WEBHOOK_SECRET_TOKEN` заполнен;
- cron задачи запускаются внутри backend через APScheduler.

---

## 6. Быстрый чеклист

- [ ] В `.env` заполнены `PRICE_APPROVAL_CHAT_IDS` (или legacy `PRICE_APPROVAL_CHAT_ID`) и `PRICE_PUBLISH_CHAT_IDS`
- [ ] LLM: `openai_compatible` + `LLM_BASE_URL` провайдера + Restart backend после правки Coolify
- [ ] Задан `PARSER_API_TOKEN` (если нужны каналы) и `PARSER_API_URL` на порту **8000**
- [ ] Проверка без логов: `/menu` → **Прайс** → «▶ Запустить прайс» (прайс-пост среди **3 последних** в канале). По умолчанию черновик с максимальной закупкой между каналами и наценкой (`MANUAL_PRICE_USE_MARKUP=true`), либо `[ALERT]` / текст причины — тишины быть не может
- [ ] В БД есть активные `markup_rules` (хотя бы `*`)
- [ ] У нужных поставщиков заполнен `price_channel_id` **или** они шлют `прайс` в ЛС
- [ ] Парсер развёрнут и подписан на каналы (для channel_post)
- [ ] APScheduler job на morning-price активна
- [ ] Бот добавлен в чаты approve и в канал публикации: `/menu` → «Публикация прайса» (добавление отклоняется, если бот канала не видит)

---

## 8. Security/Deploy доп. требования

- Backend и PostgreSQL должны быть доступны только локально (`127.0.0.1`) и публиковаться наружу через reverse proxy.
- Применить конфиг `deploy/nginx.conf.example` (rate limits для `/telegram/webhook` и `/jobs/*`, `client_max_body_size 256k`).
- Использовать только непустые секреты в `.env` (`POSTGRES_PASSWORD`, `WEBHOOK_SECRET`, `TELEGRAM_WEBHOOK_SECRET_TOKEN`).
- Перед запуском в проде применить миграции: `alembic upgrade head` (backend, session Postgres :5432). Канал Telegram Business: см. `TELEGRAM_BUSINESS_SETUP.md` (миграция `0008`, `setWebhook`, BotFather).

---

## 9. Текущий статус parser-сервиса

Код **`tg-channel-parser/`** в репозитории. Prod на Coolify (smoke 2026-09-06): stack Running, migrate `0002` после `606d9ab`+`83d4bca`, сеть `coolify`, smoke из bot-saller успешен, каналов `[]`.

Публичная проверка 2026-09-09: backend `/health` `db: ok`. LLM-ключи в Coolify **не** равны рабочему парсингу, пока `LLM_PROVIDER` не `openai_compatible` и контейнер не перезапущен. Осталось для morning-price: канал active, `price_channel_id`, `markup_rules`, чаты approve/publish. Подробно — `СЕРВИСЫ.md` § «Готовность».

MVP: `supplier_price_source`, worker = resolve + download_media. Ollama/AI — вне текущего prod scope.

`auth_cli` на VPS: `TELEGRAM_SESSION_STRING=placeholder` + `docker compose … run --rm -it --no-deps tg-runtime python -m app.mtproto.auth_cli`. После Redeploy parser `PARSER_API_URL` остаётся `http://tg-parser-api:8000`.

---

## 7. Как пользоваться после настройки

1. В 11:00 МСК APScheduler запускает `morning_price` (после окна публикации в каналах 08:00–11:00).
2. Черновик приходит в `PRICE_APPROVAL_CHAT_IDS` и в ЛС владельцев с `dm_ok`.
3. Сотрудник пишет (или жмёт ✅/❌ в карточке черновика):
   - `/approve_price {id}` — публикация прайса в активные каналы из `price_publish_channels` (список: `/menu` → «Публикация прайса»; `PRICE_PUBLISH_CHAT_IDS` — fallback)
   - `/reject_price {id}` — отклонение
4. По входящей заявке (`/ask`) при включённых `CHANNEL_SKU_PRICE_PROJECTION_ENABLED` + `CHANNEL_PRICE_OFFER_ENABLED` сотруднику приходит карточка «цена из прайс-канала»: клиенту она уходит только после кнопки «Отправить клиенту» (`docs/PRICE_PUBLICATION_RUNBOOK.md`).
