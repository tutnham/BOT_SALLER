# Project Overview & Guidelines: Zakupki-Bot Ecosystem

This repository houses a dual-service architecture designed to automate hardware purchasing, supplier price tracking, and analytics in Moscow.

## Architecture Architecture Overview

1. **Zakupki-Bot (Main Application)**
   - **Role:** Webhook-driven bot core, purchase workflow management, negotiation state machine, supplier messaging templates, analytics generation.
   - **Stack:** Python 3.11+, FastAPI, PostgreSQL, SQLAlchemy 2.x, Alembic, APScheduler (in-process cron).
   - **Primary Spec:** `Техническая документация  бот для закупок.md` (Source [6])

2. **tg-channel-parser (Standalone Userbot Microservice)**
   - **Role:** MTProto userbot parsing Telegram channels (for daily supplier prices or monitoring). Serves internal FastAPI to Zakupki-Bot; MVP scope is `supplier_price_source` + media download.
   - **Stack:** Python 3.11+, Pyrogram (MTProto), PostgreSQL (`tg_parser` database), separate Coolify Compose stack.
   - **Primary Spec:** `TG_CHANNEL_PARSER_DOCUMENTATION.md` (Source [4])
   - **Ops:** `СЕРВИСЫ.md`, `PHASE4_SETUP.md`

---

## Critical Rules & Non-Negotiables

1. **Strict Service Isolation:**
   - **Zakupki-Bot** and **tg-channel-parser** MUST NOT share PostgreSQL databases or ORM models.
   - **Zakupki-Bot** communicates with the Parser exclusively over HTTP API via `PARSER_API_URL` and `PARSER_API_TOKEN` (Source [4], Source [6]).
   - **No Userbot Code in Main Bot:** The main bot operates solely on Telegram Bot API (direct webhook) (Source [6]). MTProto/Pyrogram code lives strictly inside `tg-channel-parser` (Source [4]).

2. **Strict LLM Constraints:**
   - **No Financial Calculations or Decision Making:** LLMs are restricted strictly to structured text extraction (JSON mode with Pydantic validation) and HTML formatting (Source [6]). The bot may deterministically select the lowest eligible quote for client pricing; it must not auto-confirm a purchase (`Deal`).
   - **Jev is not LLM_PROVIDER:** TypeSafe Jev (`JEV_*`) may only classify whether a supplier message is a price and which supplied candidate it refers to. Application code applies thresholds. Jev must not calculate prices, markup, best quote, or deals. Default is disabled; shadow mode must not change binding. Runbook: `docs/JEV_RUNBOOK.md`.
 - **Client price publication:** the first valid same-day price is published once via the outbox when `AUTO_PUBLISH_FIRST_VALID_PRICE=true` (`docs/PRICE_PUBLICATION_RUNBOOK.md`). An exact SKU from the approved price list is published only when `PRICE_LIST_INSTANT_ANSWER_ENABLED=true`; `false` disables that publication. Supplier RFQ (DM `/ask`, `/bargain`, `/recheck`) is not used in production runtime. Markup stays in `markup_service`; the client text is a fixed template. The request-card button «Проверить парсер» publishes the highest same-day parser purchase plus markup once, and tells the bot chat (not the client) when a cheaper supplier price exists. The price list keeps the highest same-day purchase per SKU. Staff see who is cheaper in collected prices; that purchase and supplier never go to the client. Later supplier quotes in the client group use Bot API Ephemeral Messages to staff/owners only (`docs/STAFF_EPHEMERAL_PRICES.md`); bot must be group admin.
   - **No Competitor Price Leakage:** Supplier bargaining templates must NEVER include or reveal competitor prices (Source [6]).
   - **Confidence Threshold:** Any LLM response with `confidence < CONFIDENCE_THRESHOLD` (default 0.75) must fall back to raw human text without automated quote creation (Source [6]).

3. **Database & Idempotency:**
   - All DB Schema changes MUST be driven by Alembic migrations (separate migration chains for `zakupki` and `tg_parser`) (Source [4], Source [6]).
   - All incoming webhooks must verify `update_log.tg_update_id` for idempotency (Source [6]).
   - All database tables must strictly maintain unique indexes on Telegram IDs and post message IDs (Source [4], Source [6]).

4. **Security & Secrets:**
   - `TELEGRAM_SESSION_STRING`, `api_id`, `api_hash`, DB passwords, and API tokens must exist ONLY in `.env` files (Source [4], Source [6]).
   - Ensure `.env` and `*.session` remain strictly ignored in `.gitignore` (Source [4], Source [13]).

---

## Reference Map

- **System System Architecture & Bot Logic:** Refer to `Техническая документация  бот для закупок.md` (Source [6])
- **Channel Parser & MTProto Spec:** Refer to `TG_CHANNEL_PARSER_DOCUMENTATION.md` (Source [4])
- **Archived workflow JSON:** `docs/archive/n8n_workflow_zakupki_bot.json` (rollback only; see `docs/archive/README.md`)
- **Agent Guidelines & Phased Roadmap:** Refer to `AGENTS.md`

---

## Current Repository Scope

- This repository contains **`backend/`** (Zakupki-Bot) and **`tg-channel-parser/`** (MTProto microservice).
- Production: backend on Coolify + Supabase; parser on Coolify as private Compose stack (see `СЕРВИСЫ.md`).
- **Telegram Business channel:** BotFather Business Mode + Premium на аккаунте клиента. Код — backend (`business_connections`, `supplier_chats.business_dm`, webhook). Пошаговый запуск в проде: `TELEGRAM_BUSINESS_SETUP.md`. MTProto не используется.