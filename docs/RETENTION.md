# Ретеншн и аудит

## Что удаляется

Задача `retention` в 03:30 по `TZ`. Пока `RETENTION_DRY_RUN=true`, она только считает строки и пишет это в `admin_audit_log`.

Физическое удаление включается только если **одновременно** `SCHEDULER_ENABLED=true` (контейнер `backend-scheduler`) и `RETENTION_DRY_RUN=false`. На web/worker в `docker-compose.yml` зафиксировано `RETENTION_DRY_RUN=true`, чтобы общий `.env` случайно не включил delete на HTTP-процессе. В Coolify `RETENTION_DRY_RUN=false` выставляют **только** у приложения scheduler. У scheduler нет HTTP. `/health/details` на web показывает конфигурацию web-процесса. Факт запуска scheduler проверяют по `last_retention_run.live_deletes`.

Когда live-режим активен, один запуск удаляет не больше `RETENTION_BATCH_SIZE` строк каждого вида:

- `webhook_inbox` со статусом `done` и `processed_at` старше `RETENTION_INBOX_DAYS`
- `telegram_outbox` со статусом `sent` и `sent_at` старше `RETENTION_OUTBOX_DAYS`
- `parse_cache` старше `RETENTION_PARSE_CACHE_DAYS`
- `price_list_drafts` в статусах `superseded`/`rejected` и старые `approved`, кроме **последнего** утверждённого драфта (`PRICE_DRAFT_RETENTION_DAYS`, по умолчанию 7)
- строки `price_list_items` каскадом вместе с удалёнными драфтами
- `parsed_items` и `raw_prices` старше того же срока
- `job_runs` старше `RETENTION_JOB_RUNS_DAYS` (по умолчанию 30)

`pending`, `processing`, `dead`, `uncertain` и заявки, сделки, котировки, сообщения не удаляются. Финансовая история остаётся. Сбой удаления шлёт алерт оператору (`alert_on_failure=true` у джоба retention).

### `parse_cache` после отключения RFQ

Kind **`supplier_reply`** в runtime **больше не пишется** (inbound RFQ и `handle_reply` сняты). В таблице могут остаться только **исторические** строки до отключения RFQ. Ночной retention удаляет их по `RETENTION_PARSE_CACHE_DAYS` как обычный cache — это безопасно: повторный разбор возможен только там, где ещё есть живой writer (`price_list`, normalize заявки и т.д.). Перед `RETENTION_DRY_RUN=false` в prod сверить dry-run count по `parse_cache`; резкий скачок без роста inbox/outbox — ожидаем при первой ночи после недели стабильности.

## Включение в prod (C4)

Дефолт `RETENTION_DRY_RUN=true` означает, что в проде `webhook_inbox`, `telegram_outbox` и `parse_cache` растут, пока ретеншн явно не включён. Порядок включения:

1. Дождаться ночного запуска (03:30 `TZ`) и посмотреть отчёт dry-run в `admin_audit_log`: сколько строк каждого вида попадает под удаление.
2. Убедиться, что counts соответствуют ожиданиям (очистка `parse_cache` не теряет данные: он ключуется по контенту, и его очистка лишь вызывает повторный разбор тех же постов).
3. Выставить `RETENTION_DRY_RUN=false` **только на backend-scheduler** (Coolify env этого приложения) и сделать Restart.
4. Префлайт: `cd backend && python -m scripts.block_f_preflight` (ожидается `issues: []` при совпадении head Alembic и отсутствии таблиц RFQ).
5. После первого боевого запуска сверить фактические удаления с отчётом dry-run; при расхождении вернуть `true` и разобраться.

Удаление пачками не более `RETENTION_BATCH_SIZE` за запуск: если backlog большой, первые ночи удаляют частями — это нормально.

## Аудит

`admin_audit_log` не ссылается на бизнес-таблицы, поэтому удаление заявки его не сотрёт. Туда пишутся одобрение и отклонение прайса, повтор и закрытие ошибки очереди, запуск ретеншна.
