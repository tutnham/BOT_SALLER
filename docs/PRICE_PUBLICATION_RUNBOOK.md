# Публикация клиентской цены

## Режим без RFQ

RFQ снят с runtime: флага `SUPPLIER_RFQ_ENABLED` больше нет. Бот не пишет поставщикам.

- Клиентская цена берётся **только** из последнего утверждённого прайса каналов
  (`tg-channel-parser` → утренний прайс → утверждение владельцем). Бот не пишет
  поставщикам в личку и Business; `/bargain`, `/recheck` и повтор рассылки
  сняты с runtime.
- Пересборка прайса за тот же день обновляет существующий `approved` драфт и
  его `price_list_items`, а не создаёт параллельные утверждённые копии.
- `PRICE_LIST_INSTANT_ANSWER_ENABLED=true` (в `.env.example` включено): `/ask`
  в чате заявки сразу пишет «Запрос принят», ищет точное совпадение SKU в
  утверждённом прайсе и публикует цену в этот же чат через outbox ровно один
  раз (раздел «Мгновенная цена» ниже).
- При `AUTO_PUBLISH_FIRST_VALID_PRICE=true` общий `create_request` ( `/ask` в группе,
  мини-апп `POST /conversations/{id}/ask`, экран «Новый запрос») после промаха
  утверждённого прайса пробует `publish_parser_price_safe` (максимум сегодняшней
  закупки парсера плюс наценка, один раз через outbox); при успехе промах не
  считается. При `false` шаг парсера не вызывается — только промахи и алерты.
- Промах поиска не молчит. В чат заявки уходит только «Цены в прайсе нет»
  (или «Не по всем позициям есть цена в прайсе», если часть позиций нашлась).
  Причина (`no_approved_price_list`, `price_list_stale`, `sku_not_in_price_list`,
  `sku_no_purchase_source`, `sku_unparsable`), дневной счётчик
  `price_lookup_miss:<дата>:<код>`, метрика `zakupki_price_lookup_miss`
  (метка `code`), алерт и кнопка «Найти цену в прайсе» остаются у сотрудника
  и операторов (`app/services/parser_diagnostics.py`). Если цена уже
  отправлена (`price_state=published`), повтор отвечает, что цена уже у
  клиента, и промах не считает.
- `PRICE_LIST_INSTANT_ANSWER_ENABLED=false`: клиентской
  цены нет, заявка `unresolved`, алерт промаха не уходит. В чат заявки всё
  равно уходят «Запрос принят» и «Цены в прайсе нет».
- Пакетный `/ask`: подтверждение публикует точный SKU без порога
  `CONFIDENCE_THRESHOLD`. Порог остаётся только у legacy RFQ. Промах пакета
  в чат подтверждения пишет «Цены в прайсе нет»; причина и кнопка — персоналу.
- Прайс действует `PRICE_LIST_MAX_AGE_HOURS=26` часов от утверждения; более
  старый не используется для ответа клиенту (`price_list_stale`).
- Каждая позиция черновика пишется строкой в `price_list_items`
  (бренд, семейство, поколение, вариант, память, цвет, страна, клиентская цена
  с наценкой). JSON `price_list_drafts.items` не заменяется. «Собранные цены»
  и «Новый запрос» идут по этому дереву: категория → поколение → модель →
  память → цвет → страна и цена. «Прочее» не идёт по поколениям: сразу
  список названий товаров. На кнопке и в тексте шага цена видна целиком,
  длинное имя ужимается. В клиентской группе каждый шаг правит тот же
  ephemeral-пузырь (`editEphemeralMessageText`), новое сообщение на клик
  не пишется. На листе с одной страной «Новый запрос»
  создаёт заявку и публикует цену в тот же чат. «Ввести вручную» оставляет
  прежний свободный текст. Промпт разбора прайса просит у модели поля
  `brand` / `family` / `generation` / `variant`; если их нет, название
  режется тем же нормализатором, что и заявки. Поле `sim` различает
  конфигурации в одной строке модели: «1Sim+Esim» → `1 SIM + eSIM`, только
  «Esim» → `eSIM`; они не сливаются в один `sku_key`. При записи
  `parsed_items` SIM берётся с однозначной строки сырья с той же ценой;
  перед утренней и ручной агрегацией `repair_parsed_item_sim_from_raw`
  подтягивает `sim`/`sku_key` у уже разобранных постов за сегодня. На листе
  «Собранные цены» и при «Новом запросе» на листе отличающиеся SIM видны в
  подписи листа (регион + SIM).
- Синхронизация каналов: `PRICE_SYNC_INTERVAL_MINUTES=30` (0 = выкл) в часы
  `PRICE_SYNC_CRON_HOURS=12-20` (job `/jobs/price-sync`).
- Частичная потеря строк на наценках (`PRICE_DROP_ALERT_RATIO=0.30`) алертится
  (`alert_morning_price_partial`), черновик при этом всё равно создаётся.
- Сделка фиксируется кнопкой «Зафиксировать сделку» или `/deal <id> <цена>` по
  уже опубликованной цене.
- Разделы ниже про поставщиков и автопубликацию ответов описывают снятый
  RFQ-режим. Вернуть его переменной окружения нельзя.

## Поведение (legacy RFQ, `SUPPLIER_RFQ_ENABLED=true`)

- При `PRICE_LIST_INSTANT_ANSWER_ENABLED=true` отметка бота сотрудником в чате клиента сначала ищет цену в последнем утверждённом прайсе. Совпадение сразу публикуется клиенту, поставщикам запрос не уходит. Нет совпадения — обычный запрос поставщикам, служебные сообщения только персоналу.
- Каждый запрос без совпадения с утверждённым прайсом уходит поставщикам. Сегодняшний кэш `daily_sku_prices` цену в чат заказчика не подставляет.
- Первый подходящий ответ по этой заявке публикуется сразу: закупочная цена плюс наценка из `markup_rules`. Поздние копятся внутри. Более низкая поздняя цена даёт сотруднику уведомление с кнопками. Замена цены у заказчика — только после повторного подтверждения.
- Полночь не отзывает уже отправленную цену. Исторические котировки не удаляются.
- Пакетная заявка (многострочный `/ask`, `batch_id`): при `AUTO_PUBLISH_FIRST_VALID_PRICE=true` первая валидная цена публикуется так же, как по одиночной. При выключенном флаге поштучные цены в чат не уходят — клиенту отправляется только сводный прайс кнопкой «Опубликовать» (`publish_batch_to_client`).

## Топология процессов (обязательно)

Клиентская цена ставится в `telegram_outbox` (`kind='client_price'`, `status='pending'`). Отправляет её процесс с арендой строки: отдельный `backend-worker` и, при `CLIENT_PRICE_INLINE_DELIVERY=true` (по умолчанию), тот же цикл внутри web. Две доставки одной строки не будет: захват через `FOR UPDATE SKIP LOCKED`. Флаг `OUTBOX_DELIVERY_ENABLED` на клиентскую цену не влияет.

| Процесс | Команда | Назначение |
| --- | --- | --- |
| web | `uvicorn app.main:app` | webhook, jobs, API |
| **backend-worker** | `python -m app.workers.main` | доставка `telegram_outbox` (включая клиентские цены), обработка inbox |
| scheduler | `python -m app.scheduler` | cron-задачи |

При `AUTO_PUBLISH_FIRST_VALID_PRICE=true` и `CLIENT_PRICE_INLINE_DELIVERY=false` без живого воркера цена помечается опубликованной в БД (`request_price_selections`, `price_state=published`), но **в Telegram не уходит**. С включённой inline-доставкой web сам забирает очередь и пишет heartbeat `worker`, поэтому `/ready` не требует отдельного процесса. `/health/details` показывает `pending_client_prices` и `oldest_client_price_age_seconds`.

## Цены ботов поставщиков

Снимок бота попадает в черновик утреннего прайса и в проекцию `channel_sku_prices` только после `SUPPLIER_BOT_INGEST_ENABLED=true`. Клиентское сообщение из этой цены не создаётся, пока `SUPPLIER_BOT_AUTO_PUBLISH_ENABLED=false` (значение по умолчанию). Ручной `/price` от поставщика этот флаг не закрывает. Дата цены — время сообщения в Telegram, не время забора.

## Флаги

| Переменная | По умолчанию | Эффект |
| --- | --- | --- |
| `SUPPLIER_RFQ_ENABLED` | `false` | `false` — режим без лички с поставщиками (цены только из прайса); `true` — legacy RFQ (`/bargain`, `/recheck`, DM поставщикам) |
| `AUTO_PUBLISH_FIRST_VALID_PRICE` | `false` | Kill switch автопубликации (legacy RFQ) |
| `CLIENT_PRICE_INLINE_DELIVERY` | `true` | Web сам забирает `telegram_outbox`, если отдельный worker остановлен |
| `CLIENT_PRICE_PUBLICATION_POLICY` | `first_valid_today` | Политика выбора |
| `CONTINUE_COLLECTING_AFTER_PUBLICATION` | `true` | Сбор цен после публикации |
| `NOTIFY_EMPLOYEE_ON_BETTER_LATE_PRICE` | `true` | Уведомление о более низкой поздней цене |
| `DAILY_PRICE_REUSE_ENABLED` | `true` | Обновляет дневную проекцию SKU; в чат заказчика не подставляется |
| `PRICE_LIST_INSTANT_ANSWER_ENABLED` | `false` в коде, `true` в `.env.example` | Мгновенная цена клиенту из последнего утверждённого прайса; при совпадении RFQ поставщикам не уходит |
| `PRICE_LIST_MAX_AGE_HOURS` | `26` | Прайс старше этого срока не отвечает клиенту (`price_list_stale`) |
| `PRICE_SYNC_INTERVAL_MINUTES` | `30` | Интервал синхронизации прайс-каналов (0 = выкл) |
| `PRICE_SYNC_CRON_HOURS` | `12-20` | Часы дня, когда синхронизация выполняется |
| `PRICE_DROP_ALERT_RATIO` | `0.30` | Доля строк, выпавших из черновика на наценках, при которой алертит `alert_morning_price_partial` |
| `MANUAL_PRICE_USE_MARKUP` | `true` | Ручная кнопка «▶ Запустить прайс»: максимальная закупка между каналами + наценка, как в кроне |
| `CHANNEL_SKU_PRICE_PROJECTION_ENABLED` | `false` | Наполнять проекцию `channel_sku_prices` (цены каналов в канонических ключах заявок) |
| `CHANNEL_PRICE_OFFER_ENABLED` | `false` | Карточка «цена из прайс-канала» сотруднику по входящей заявке |
| `CHANNEL_PRICE_MAX_AGE_MINUTES` | `1440` | Возраст снимка канала, после которого оффер не предлагается и не подтверждается |
| `PRICE_PUBLISH_VIA_OUTBOX` | `false` | Утверждённый прайс публикуется через `telegram_outbox` вместо прямой отправки |

## Утверждённый прайс: черновик → канал публикации

Цели публикации — таблица `price_publish_channels` (экран меню «Публикация
прайса»: добавить / выкл. / удалить). `PRICE_PUBLISH_CHAT_IDS` остаётся
fallback: при первом обращении строки из env переносятся в таблицу
(`seed_publish_channels_from_env`), поэтому выключенный в боте канал не
включится снова после рестарта.

- Владелец жмёт «✅ Утвердить» → `approve_price_draft` собирает
  `price_list_published_html` (дата по бизнес-дню `TZ`, группы по категориям
  дерева наценок, суммы в формате `47 000 ₽`, текст канала экранирован).
- Пост в канал пишет **аккаунт парсера** (MTProto в `tg-runtime`), не бот.
  Канал в меню принимается только если этот аккаунт — администратор с правом писать.
  `tg-runtime` должен быть жив, иначе проверка и отправка отвечают ошибкой.
- `PRICE_PUBLISH_VIA_OUTBOX=false` (по умолчанию): web сразу ждёт отправку через API парсера;
  частичный сбой даёт `approved_partial`.
- `PRICE_PUBLISH_VIA_OUTBOX=true`: на каждую активную цель ставится одна строка
  `telegram_outbox` (`kind='price_publish'`, `parse_mode='HTML'`,
  `dedupe_key='price_publish:{draft_id}:{chat_id}'`), итог — `approved_queued`.
  Сбой уходит в ретрай и DLQ вместо тихой потери (история OPS-008).
- Ни в `price_list_drafts.items`, ни в публикуемое сообщение не попадают закуп,
  наценка и имя поставщика. Владельцу уходит одно сообщение: дельта к последнему
  утверждённому прайсу (канал закупа только у изменившейся строки, из
  `review_sources`). «Утвердить» публикует весь черновик. «Утвердить актуальный»
  публикует самый новый `pending` и после успеха ставит остальным `superseded`
  без поста в канал. Новый сбор тоже оставляет в очереди один `pending`.
- Если активных каналов нет, прайс не публикуется молча: в очереди нет строк,
  операторам уходит предупреждение, а экран «Публикация прайса» показывает,
  что добавить.

Проверка застрявшей публикации:

```sql
SELECT id, chat_id, status, attempts, last_error, created_at
FROM telegram_outbox
WHERE kind = 'price_publish' AND status IN ('pending','processing','dead')
ORDER BY created_at;
```

## Мгновенная цена из утверждённого прайса

При включённом `PRICE_LIST_INSTANT_ANSWER_ENABLED` одиночный и пакетный `/ask`
сначала проверяют последний черновик со статусом `approved`, `approved_partial`
или `approved_queued` (порядок по `approved_at DESC, id DESC`). `approved_partial`
и `approved_queued` — исходы доставки прайса, не частичное утверждение позиций.

- Ключ позиции `items[].sku_key` (`model|storage|color|region|sim`) переводится
  через `bridge_parsed_to_canonical` и сравнивается с `requests.canonical_sku_key`.
  Цвет, память и регион не угадываются; не-iPhone и неизвестные модели дают фолбэк.
- Клиентская цена — `items[].our_price`, закуп — `review_sources[].purchase`.
  Пустой `review_sources` или отсутствие строки для того же `sku_key` запрещает использование позиции: ручной прайс без наценки содержит закуп и не должен уходить клиенту как розничная цена.
- Прайс старше `PRICE_LIST_MAX_AGE_HOURS` (26 часов от `approved_at`) не используется: причина `price_list_stale`.
- При совпадении создаётся `request_price_selections` (`status='published'`,
  `selection_reason='approved_price_list'`, ключ `request:{id}:price-list`) и одна
  строка outbox `supplier_quote_parsed` в чат заявки. Туда же уже ушло
  «Запрос принят». `price_state='published'`, RFQ поставщикам не отправляется,
  карточка канального оффера не создаётся. Служебное «цена отправлена клиенту»
  видят сотрудник и операторы, не чат заявки.
- При отсутствии совпадения: в режиме без RFQ бот не обращается к поставщикам.
  Чат заявки получает «Цены в прайсе нет» без кода причины. Промах получает
  причину (`parser_diagnostics`), сотруднику и операторам доступна кнопка
  «Найти цену в прайсе». Когда владелец утверждает прайс
  (`approved`, `approved_partial`, `approved_queued`), открытые заявки без
  опубликованной цены проходят тот же поиск сами. Совпадение публикует цену
  клиенту один раз и пишет сотруднику `price_lookup_done`. Повторный промах
  не алертится. Кнопка «Проверить парсер» на карточке заявки смотрит сегодняшние
  разобранные посты парсера по точному SKU. Клиенту уходит самая дорогая закупка
  плюс наценка, один раз. Если есть дешевле, в чат с ботом (не заказчику) пишется
  закуп и поставщик. Прайс берёт максимальную закупку по SKU. Более дешёвую цену и поставщика видит сотрудник, не заказчик. В legacy-режиме выполняется прежний
  сценарий: канальный оффер сотруднику и запрос поставщикам. Клиент не видит ни
  закуп, ни поставщика, ни номер заявки, ни служебные подтверждения; ack уходит
  в личку сотруднику.

Проверка и откат: `pytest tests/test_price_list_instant_answer.py`. Откат —
`PRICE_LIST_INSTANT_ANSWER_ENABLED=false`, без миграций и потери уже созданных заявок.

## Стадия 2: `/cheaper N` / «дешевле»

Только явная команда сотрудника (или NL «дешевле», «найди дешевле», «сделай
дешевле»). NL «можно дешевле» остаётся `/bargain` и требует целевую цену.

- Нужен `CHANNEL_SKU_PRICE_PROJECTION_ENABLED=true`; свежесть проверяется по
  `CHANNEL_PRICE_MAX_AGE_MINUTES` от даты исходного поста.
- Новая цена публикуется только если клиентская цена ниже отправленной, а закуп
  канала не ниже текущего закупа. Старая строка становится `superseded`, новая получает
  следующую `selection_version`, ключ `request:{id}:cheaper:v{version}`.
- Если закуп канала ниже текущего, клиенту ничего не уходит: владельцы и сотрудники
  получают ephemeral в группе и уведомление в личку. Закуп и поставщик не видны клиенту.
- Все ответы `/cheaper` и NL уходят в личку сотрудника (`staff_chat_id`), не в
  клиентскую группу. Клиент получает только шаблон цены `supplier_quote_parsed`.

Автотесты: `backend/tests/test_price_list_instant_answer.py`.

## Оффер цены из прайс-канала по заявке

`CHANNEL_SKU_PRICE_PROJECTION_ENABLED` + `CHANNEL_PRICE_OFFER_ENABLED`:

- по созданию заявки (`/ask`, пакетный `/ask`) бот ищет свежую цену позиции в
  `channel_sku_prices` и ставит сотруднику ephemeral-карточку «цена из
  прайс-канала» с кнопками «Отправить клиенту» / «Отмена»;
- до нажатия кнопки в клиентский чат не уходит ничего: пишется только строка
  `request_price_selections` со `status='proposed'`, `price_state` не
  меняется (`tests/test_channel_price_no_auto_publish.py`);
- по «Отправить клиенту» цена проверяется повторно (свежесть, та же сумма) и только
  потом ставится в очередь клиентского сообщения
  (`kind='client_price'`, `dedupe_key='request:{id}:first-client-price'`); устаревшая
  или заменённая цена даёт `stale` / `already` вместо отправки.

При выключенном флаге (`AUTO_PUBLISH_FIRST_VALID_PRICE=false`):

- В группу **публично** уходит только **первая** котировка с ценой по заявке (шаблон без поставщика).
- Каждая **следующая** котировка, исправление и смена цены — только сотрудникам и владельцам через **Ephemeral Messages** в том же чате (закуп и поставщик не видны остальным участникам). Подробно: `docs/STAFF_EPHEMERAL_PRICES.md`.

## Деплой

1. Бэкап БД.
2. Деплой с `SUPPLIER_RFQ_ENABLED=false`, `AUTO_PUBLISH_FIRST_VALID_PRICE=false`, `PRICE_LIST_INSTANT_ANSWER_ENABLED=false`.
3. `alembic upgrade head`. Текущий head backend — `0036_supplier_bot_inbox`. Миграции `0032_parsed_sku_key_slugs`, `0033_price_draft_review_sources`, `0034_channel_sku_prices`, `0035_price_publish_channels`, `0036_supplier_bot_inbox` добавляют колонки и таблицы, поведение по умолчанию не меняют.
4. `python -m scripts.ensure_owners --telegram-id <id>`.
5. Владелец пишет боту `/start`, проверка `/menu`.
6. Проверка: вчерашняя цена не предлагается, повторная публикация не создаёт второе сообщение.
7. Доставка. При `CLIENT_PRICE_INLINE_DELIVERY=true` (по умолчанию) отдельный worker не обязателен: web забирает `telegram_outbox` сам. Поднимать `backend-worker` (`python -m app.workers.main`, те же `DATABASE_URL` и `TELEGRAM_BOT_TOKEN`) нужно, если inline-доставка выключена или включён любой из `WEBHOOK_ASYNC_ENABLED`, `AUTO_PUBLISH_FIRST_VALID_PRICE`, `PRICE_PUBLISH_VIA_OUTBOX`, `CHANNEL_PRICE_OFFER_ENABLED`. Без живого дренажа `/ready` отдаёт 503 `worker`, а `approve_price_draft` при outbox и выключенном inline возвращает `delivery_unavailable` и не ставит черновик в `approved`.
8. Для мгновенных цен включить `PRICE_LIST_INSTANT_ANSWER_ENABLED=true`; для `/cheaper` также нужен `CHANNEL_SKU_PRICE_PROJECTION_ENABLED=true` (Coolify env → Redeploy web и worker).
9. Включить `AUTO_PUBLISH_FIRST_VALID_PRICE=true` (Coolify env → Redeploy web и worker).

## Проверка после включения

1. Тестовый запрос из группы → первый ответ поставщика → в группе ровно одно **публичное** сообщение с клиентской ценой. Второй поставщик → публичного дубликата нет; у сотрудника/владельца ephemeral с закупом (см. `docs/STAFF_EPHEMERAL_PRICES.md`). При включённой автопубликации первая карточка — из outbox, правило для второй цены то же.
2. SQL-контроль застрявших публикаций:

```sql
SELECT id, request_id, chat_id, status, attempts, last_error, created_at
FROM telegram_outbox
WHERE kind = 'client_price' AND status IN ('pending','processing','dead')
ORDER BY created_at;
```

Пустая выборка — норма. Строки в `pending` дольше пары минут — воркер не работает.
3. `GET /ready` → 200; при мёртвом воркере → 503 `reasons:["worker"]`.
4. `GET /health/details` → `pending_client_prices`, `oldest_client_price_age_seconds`, `pending_price_publishes`, `oldest_price_publish_age_seconds`, `price_publish_via_outbox`; метрика `zakupki_outbox_pending` (пороги — `docs/OBSERVABILITY.md`).
5. Мгновенный сценарий: `/ask` сотрудником с товаром из утверждённого прайса → в клиентской группе только «По вашему запросу\nЦена: X ₽», без RFQ поставщикам; сотруднику в личку приходит ack.
6. `/cheaper N`: ниже клиентская цена → одна новая публичная цена; ниже закуп → публичного сообщения нет, только ephemeral персоналу и DM инициатору.

## Откат

`SUPPLIER_RFQ_ENABLED=true` возвращает legacy-режим: личка/Business с
поставщиками, `/bargain`, `/recheck`, повтор рассылки — без миграций и потери
данных.

`PRICE_LIST_INSTANT_ANSWER_ENABLED=false` отключает мгновенные ответы из прайса.
В режиме без RFQ после этого клиентских цен нет (только ручные сценарии), в
legacy-режиме остаётся обычный RFQ. Без миграций.

Без даунграда схемы: `PRICE_PUBLISH_VIA_OUTBOX=false`, `CHANNEL_PRICE_OFFER_ENABLED=false`, `CHANNEL_SKU_PRICE_PROJECTION_ENABLED=false`, `MANUAL_PRICE_USE_MARKUP=false` возвращают поведение до этой работы (публикация прямым `send_message` по env, карточек «цена из прайс-канала» нет, ручная кнопка — как раньше).

`AUTO_PUBLISH_FIRST_VALID_PRICE=false` останавливает автопубликацию. Сбор цен и карточки продолжают работать. Откат только серии прайс-каналов к состоянию после `0035_price_publish_channels`: из `backend/` выполнить `alembic downgrade 0035_price_publish_channels`. Откат до `0027_supplier_ai_decisions` дополнительно снимает `0035`…`0028`, включая `price_publish_channels`, `channel_sku_prices`, `review_sources` и `raw_prices.post_date`. Номер версии внутри одной заявки сериализуется `pg_advisory_xact_lock(CAST(hashtext(key) AS bigint))`.
