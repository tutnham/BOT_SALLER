# Пассивная лента бота поставщика

Сборщик читает диалог, в который бот поставщика сам присылает прайс. Команды, callback и `/start` этот режим не шлёт. Исполнитель команд остаётся выключенным: `SUPPLIER_BOT_PILOT_ENABLED=false`.

В меню владельца вкладка видна без рассылки поставщикам: Меню → Прайс → Боты поставщиков. Сбор включается двумя флагами: `SUPPLIER_BOT_FEED_ENABLED=true` на `tg-runtime` и `SUPPLIER_BOT_INGEST_ENABLED=true` на backend. Пока они выключены, экран прямо пишет, что лента не читается.

## Когда источник можно включить

Нужны все четыре вещи:

- `consent_ref` — ссылка на согласие поставщика;
- `approved_by` и `approved_at`;
- `peer_resolve_state=resolved` и числовой `bot_peer_id` (бот или личный диалог, не канал);
- `SUPPLIER_BOT_FEED_ENABLED=true` на процессе `tg-runtime`.

Без `consent_ref` источник не создаётся. Согласие фиксирует, что поставщик разрешил читать свой прайс этой пользовательской сессией. Username, в том числе `@vsegopomnogu_bot`, согласием не является. OPS-021 остаётся открытым, пока паспорта этого бота нет.

## Как завести источник

1. `POST /internal/supplier-bot/sources` с `feed_mode`, который API сам ставит в `broadcast_feed`, паспортом `feed` и согласием. `enabled` оставить false.
2. `POST /internal/supplier-bot/sources/{key}/resolve-peer`. Метод только ставит флаг. Читает peer единственный `tg-runtime`, и только если лента включена флагом процесса.
3. Дождаться `peer_resolve_state=resolved`. Канал или супергруппа получают `peer_not_bot`.
4. `PATCH /internal/supplier-bot/sources/{key}` с `{"enabled": true}`.

Пока `SUPPLIER_BOT_FEED_ENABLED=false`, API отвечает на чтение и регистрацию. `POST /feed/snapshot` отвечает `409 feed_disabled`. Цикл сборщика в runtime не запускается.

## Полнота

`GET /internal/supplier-bot/feed/state?source_key=`.

- `ok` — на бизнес-день есть полный снимок.
- `incomplete` — частей меньше `min_parts` или нет `end_marker`, снимок не создан.
- `stale` — к дедлайну нет сегодняшней цены. Сообщение прошлого дня, забранное сегодня, сегодняшней ценой не считается.
- `ambiguous` — частей больше `max_parts`, текст попадает в служебный шум сверх лимита, файл не скачался или история обрезана предохранителем. Нужен оператор. Угаданного снимка нет.
- `paused` — источник выключен, в архиве, или выключен рубильник процесса.

Повторный сбор того же дня не создаёт второй run и не создаёт второй outbox на тот же `source_revision`.

## Kill switch

`SUPPLIER_BOT_FEED_ENABLED=false` и рестарт `tg-runtime`. Задача сборщика не создаётся. Уже записанные снимки остаются. Канальный listener утреннего прайса этот флаг не трогает.

`SUPPLIER_BOT_PILOT_ENABLED` ленту не включает и исполнителя не включает.

## Ack

`POST /snapshots/ack` значит: backend сохранил снимок в своей базе. Это не отправка цены клиенту и не доставка в чат.

## Три канала в backend

Один inbox `supplier_bot_inbox`, один разбор `ingest_bot_price`.

- `feed_snapshot` — пассивный снимок ленты из парсера. Job `POST /jobs/supplier-bot-sync`, крон 11:10 по времени приложения.
- `business_update` — живое сообщение диалога через Bot API и Telegram Business. Бот пишет от имени аккаунта клиента. Это не третий участник чата.
- `staff_click` — сообщения после того, как работник нажал отзеркаленную кнопку. Клик исполняет парсер через MTProto. Таймер и модель кликов не делают.

Ценовая дата — `telegram_message_at` или `supplier_valid_from`. `collected_at` сегодняшнюю цену из вчерашнего сообщения не делает.

Флаги backend, все по умолчанию выключены:

- `SUPPLIER_BOT_INGEST_ENABLED` — приём и пересчёт
- `SUPPLIER_BOT_AUTO_PUBLISH_ENABLED` — право попасть в клиентскую публикацию
- `SUPPLIER_BOT_BUSINESS_CHANNEL_ENABLED` — живой business-канал
- `SUPPLIER_BOT_CLICKS_ENABLED` — кнопки клика. Без эндпоинтов парсера подпись «нет транспорта», клик из backend не подменяется

Пассивный сборщик парсера включается своим `SUPPLIER_BOT_FEED_ENABLED`, не этими флагами.

Клик только через MTProto (`messages.getBotCallbackAnswer`). Bot API чужую inline-клавиатуру не нажимает и историю business-чата не отдаёт. Повтор того же `collect_request_id` второй клик не шлёт.

До кликов проверить inline-режим их бота чтением парсера (`messages.getInlineBotResults`). Если режим есть, по-товарные цены берутся без сообщений в диалог.

## Полигон

Только два наших бота. `@vsegopomnogu_bot` не используется.

- (а) `sendMessage` с `business_connection_id` доходит до бота — не подтверждено
- (б) ответ бота приходит как `business_message` — не подтверждено
- (в) правило 24 часов без входящего — не подтверждено

Пока полигон не подтверждён, `SUPPLIER_BOT_BUSINESS_CHANNEL_ENABLED` остаётся false. OPS-021 открыт, пока нет `consent_ref` и утверждённой карты кнопок.
