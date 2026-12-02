# Промт для код-ревью в новой сессии

```text
Проведи код-ревью изменений в backend/ для фичи «мгновенная цена из утверждённого прайса + /cheaper». Контекст: Telegram-бот закупок, FastAPI, SQLAlchemy async, PostgreSQL, transactional outbox. Основные изменения фичи находятся в коммите 7a324ee; он также включает параллельную работу supplier-bot/parser. Ревьюить только файлы фичи из списка ниже (git show 7a324ee -- <файлы>), не предлагать исправления вне scope. Затем проверь оставшийся git diff: там могут быть только усиления guard/idempotency в price_service.py, first_price_publication_service.py и batch_request_service.py, docs и тесты этой фичи.

Фича:
1. При /ask сотрудника в клиентской группе бот ищет точный SKU в последнем утверждённом утреннем прайсе (PriceListDraft со статусом approved/approved_partial/approved_queued) и сразу публикует клиенту только цену из items[].our_price, без запроса поставщикам. Нет матча или прайс непригоден — прежний поток с fan-out поставщикам.
2. Пустой review_sources либо отсутствие строки review_sources для того же SKU запрещает использовать позицию: ручной прайс без наценки может содержать закуп в our_price.
3. /cheaper N и NL «дешевле»/«найди дешевле»/«сделай дешевле» ищут свежую цену channel_sku_prices и публикуют её, только если клиентская цена ниже текущей. Если закуп канала ниже текущего закупа, клиенту ничего не уходит: только ephemeral владельцам/сотрудникам и подтверждение инициатору в личку.
4. PRICE_LIST_INSTANT_ANSWER_ENABLED по умолчанию false. Стадия 2 зависит от CHANNEL_SKU_PRICE_PROJECTION_ENABLED. Откат — выключение флагов, без миграций.

Файлы фичи:
- backend/app/config.py
- backend/app/services/price_service.py
- backend/app/services/first_price_publication_service.py
- backend/app/services/request_service.py
- backend/app/services/batch_request_service.py
- backend/app/services/channel_sku_price_service.py
- backend/app/handlers/employee_commands.py
- backend/app/parsers/nl_commands.py
- backend/app/templates/messages_ru.py
- backend/tests/test_price_list_instant_answer.py
- backend/tests/test_first_price_publication.py
- docs/PRICE_PUBLICATION_RUNBOOK.md
- docs/STAFF_EPHEMERAL_PRICES.md
- AGENTS.md

Проверь строго:
1. Деньги только Decimal, без float; квантование и вычисления соответствуют существующим сервисам.
2. Идемпотентность и конкурентность: partial unique idempotency_key, outbox dedupe_key, lock_price_selection, повторная проверка published под локом, гонка с publish_first_valid_price и ответом поставщика. Ключи request:{id}:price-list и request:{id}:cheaper:v{N}. Сбой instant-публикации откатывается savepoint, после чего безопасно работает supplier fallback.
3. При reprice старый published-row становится superseded ДО вставки нового, иначе нарушается partial unique index. Версии идемпотентны.
4. Клиентская группа не получает supplier names, закуп, request_id, статусы, внутренние подтверждения. В новой фиче клиенту допустим только supplier_quote_parsed (price-only); client_price_updated с request_id не использовать. Все ответы /cheaper и его NL-синонимов уходят в staff_chat_id, не в chat_id группы.
5. /cheaper проверяет доступ сотрудника к заявке через load_request_for_employee: в группе заявка должна принадлежать этой группе, в личке — этому сотруднику. Чужая заявка не публикуется и не раскрывается.
6. Матчинг ключей: draft sku_key split по | (ровно 5 частей), bridge_parsed_to_canonical, точное равенство canonical_sku_key заявки. Не угадывать цвет/память/регион; не-iPhone — fallback.
7. Guard пустого review_sources и отсутствия purchase-строки для того же SKU. Цена и закуп берутся из одного и того же SKU. Несколько совпадений — минимальная Decimal-цена.
8. Одиночный и пакетный потоки: при опубликованной цене нет supplier RFQ; send_grouped_rfq_for_batch фильтрует price_state. Повторный confirm_batch не сбрасывает published и не повторяет публикацию/RFQ. Нет матча — RFQ сохраняется.
9. NL «можно дешевле 90000 #N» остаётся bargain; новые cheaper-паттерны проверяются до bargain и не перехватывают его.
10. Детерминизм: в пути публикации нет LLM; клиентские и staff-тексты только из templates/messages_ru.py.
11. Флаг off сохраняет прежнее поведение. Новые служебные уведомления не попадают клиенту. Известные исторические отклонения (batch_id в заголовке сводки, старые NL-команды) вне scope.
12. Тесты покрывают: точный матч, fallback, пустой review_sources и отсутствие source для SKU, последний approved draft, дубли, savepoint rollback, batch RFQ и повторный confirm, DM-ack, NL cheaper/bargain, запрет чужой заявки, reprice, below_purchase.
13. Документация соответствует коду и rollout: PRICE_PUBLICATION_RUNBOOK.md, STAFF_EPHEMERAL_PRICES.md, AGENTS.md.

Проверь также фактическое состояние тестов. На Windows запускать без proxy-переменных: `env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u NODE_USE_ENV_PROXY uv run pytest -q` (иначе TEST-008 даёт ложные падения). Исторические падения TEST-005/006 и Jev-order не исправлять и не считать находками этой фичи.

Формат ответа: список находок с severity (blocker/major/minor), файл:строка, почему это проблема, конкретное исправление. Затем — что проверено и какие проверки остались (staging/реальный Telegram). Находок нет — явно скажи, что проверено и что новых проблем не найдено. Не предлагай рефакторинги вне scope.
```
