"""Application settings loaded from environment / .env (fail-fast on required secrets)."""

import re
from decimal import Decimal
from functools import lru_cache
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_TELEGRAM_SECRET_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


class Settings(BaseSettings):
    """Runtime configuration. Missing required fields raise ValidationError at startup."""

    model_config = SettingsConfigDict(
        # Prefer backend/.env; fall back to repo-root .env when running from backend/
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
    )

    # Required — fail-fast if absent/empty (env: TELEGRAM_BOT_TOKEN, DATABASE_URL, ...)
    telegram_bot_token: str = Field(min_length=1)
    database_url: str = Field(min_length=1)
    webhook_secret: str = Field(min_length=1)
    telegram_webhook_secret_token: str = Field(min_length=1)

    # Optional operational settings
    admin_alert_chat_id: int | None = None
    analytics_chat_id: int | None = None
    confidence_threshold: float = 0.75
    supplier_bind_min_score: int = 3
    supplier_bind_min_margin: int = 2
    supplier_reply_max_age_hours: int = 48
    supplier_bind_llm_threshold: float = 0.85
    # Window for retrying unbound supplier price messages after a new RFQ (0 = off).
    supplier_rebind_window_hours: int = 24
    supplier_bind_prompt_ttl_hours: int = 4
    supplier_bind_session_ttl_hours: int = 4
    supplier_correction_window_minutes: int | None = 30
    supplier_implicit_thousands_enabled: bool = True
    supplier_price_min_rub: Decimal = Decimal("1000")
    supplier_price_max_rub: Decimal = Decimal("5000000")
    supplier_batch_reply_enabled: bool = False
    daily_price_reuse_enabled: bool = True
    daily_price_max_age_minutes: int = 720
    daily_price_refresh_in_background: bool = False
    quote_collection_window_minutes: int = 60
    quote_min_valid_responses: int = 1
    auto_finalize_when_all_responded: bool = True
    auto_publish_first_valid_price: bool = False
    # Web process drains telegram_outbox with the same lease as backend-worker.
    # A stopped worker then cannot leave the client price stuck in pending.
    client_price_inline_delivery: bool = True
    client_price_publication_policy: str = "first_valid_today"
    continue_collecting_after_publication: bool = True
    notify_employee_on_better_late_price: bool = True
    supplier_single_candidate_auto_bind_enabled: bool = False
    supplier_bind_buttons_enabled: bool = False
    # Ask supplier "which request is this price for?" (confirm / ambiguous). Off: silent pending + operator inbox.
    supplier_bind_ask_enabled: bool = False
    suppliers_without_categories_policy: str = "skip_and_notify"
    tz: str = "Europe/Moscow"
    # CSV of telegram ids provisioned as owners by scripts/ensure_owners.py.
    bootstrap_owner_ids: str = ""
    # Used for NL synonym @mention gating in groups (Phase 5). Optional.
    telegram_bot_username: str | None = None
    # Public HTTPS URL for setWebhook (ops); not required at runtime.
    public_backend_url: str | None = None
    # Mini App CRM (эксперимент): kill switch, URL для кнопки меню и Secure у cookie.
    # false = маршруты отдают 403, а транскрипт клиентских бесед не пишется.
    miniapp_enabled: bool = False
    miniapp_url: str | None = None
    miniapp_cookie_secure: bool = True
    # Disable when running extra workers/replicas that must not double-fire cron.
    scheduler_enabled: bool = True
    # Web without an in-process scheduler still expects a scheduler process heartbeat.
    scheduler_expected: bool = False
    app_version: str = "0.1.0"
    commit_sha: str = "unknown"
    heartbeat_stale_seconds: int = 90
    health_details_token: str | None = None
    metrics_token: str = Field(min_length=1)
    retention_dry_run: bool = True
    retention_inbox_days: int = 30
    retention_outbox_days: int = 30
    retention_parse_cache_days: int = 14
    price_draft_retention_days: int = 7
    retention_job_runs_days: int = 30
    retention_batch_size: int = 500

    # Morning price (Phase 4)
    # Legacy single-chat setting; kept for backward compatibility with existing deployments.
    price_approval_chat_id: int | None = None
    # Preferred: CSV of chat ids so multiple people can approve price drafts.
    price_approval_chat_ids: str | None = None
    price_publish_chat_ids: str | None = None
    default_markup: Decimal = Decimal("500")
    # Ручная кнопка «▶ Запустить прайс»: минимум между каналами + наценка, как в кроне.
    # false = прежний вид (новейший пост, цена без наценки).
    manual_price_use_markup: bool = True
    # Цены прайс-каналов в канонических ключах (channel_sku_prices) и оффер по заявке.
    channel_sku_price_projection_enabled: bool = False
    channel_price_offer_enabled: bool = False
    channel_price_max_age_minutes: int = 1440
    # Новый запрос в чате заказчика берёт цену из последнего утверждённого прайса.
    price_list_instant_answer_enabled: bool = True
    # Запросы поставщикам в личке (RFQ/баргейн/перепроверка) выключены по умолчанию:
    # цены берутся только из утверждённого прайса. true = прежний режим рассылки.
    supplier_rfq_enabled: bool = False
    # Прайс старше этого срока не используется для ответа клиенту.
    price_list_max_age_hours: int = 26
    # Периодическая синхронизация прайс-каналов: интервал в минутах (0 = выкл)
    # и часы дня, в которые джоб вообще выполняется.
    price_sync_interval_minutes: int = 30
    price_sync_cron_hours: str = "12-20"
    # Доля товаров, выпавших из черновика между агрегатом и наценками,
    # при которой оператору уходит алерт о частичной потере (0..1).
    price_drop_alert_ratio: float = 0.30
    # Цены ботов поставщиков. По умолчанию выключено: приём, публикация, business и клики.
    supplier_bot_ingest_enabled: bool = False
    supplier_bot_auto_publish_enabled: bool = False
    supplier_bot_business_channel_enabled: bool = True
    supplier_bot_clicks_enabled: bool = False
    supplier_bot_collect_timeout_seconds: int = 60
    supplier_bot_collect_quiet_seconds: int = 30
    # Публикация утверждённого прайса через telegram_outbox (ретраи, DLQ, экран)
    # вместо прямой отправки в момент нажатия. false = прежний send_message.
    price_publish_via_outbox: bool = False

    # LLM (optional until Phase 3)
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_provider: str | None = None

    # LLM billing reminder (monthly). Static template; no LLM text generation.
    llm_provider_name: str = "DeepSeek"
    # Seed/bootstrap value only; runtime source of truth is app_settings table.
    llm_topup_price_text: str | None = None
    llm_topup_payment_url: str | None = None
    llm_billing_reminder_chat_id: int | None = None
    llm_billing_reminder_day: int = 1

    # Parser microservice (Phase 4)
    parser_api_url: str = "http://tg-parser-api:8000"
    parser_api_token: str | None = None
    parser_timeout_seconds: float = 15.0
    llm_timeout_seconds: float = 30.0
    llm_base_url: str = "https://api.openai.com/v1"
    ollama_base_url: str = "http://127.0.0.1:11434"

    # Pool tuning
    db_pool_size: int = Field(default=5)
    db_max_overflow: int = Field(default=10)
    db_pool_recycle: int = Field(default=1800)
    db_pool_timeout: int = Field(default=30)
    # Scheduler uses a dedicated small pool so long jobs cannot starve web workers.
    db_scheduler_pool_size: int = Field(default=2)
    db_scheduler_max_overflow: int = Field(default=3)
    db_scheduler_pool_timeout: int = Field(default=30)

    # Operational safety
    log_level: str = "INFO"
    webhook_max_body_bytes: int = 262_144
    max_message_text_len: int = 4000
    docs_enabled: bool = False

    # Async webhook / outbox rollout (mutually exclusive with sync path when enabled)
    webhook_async_enabled: bool = False
    outbox_delivery_enabled: bool = False

    # Dedicated worker (Coolify service backend-worker)
    worker_poll_interval_seconds: float = 1.0
    worker_lease_seconds: int = 60
    worker_max_attempts: int = 8
    worker_inbox_batch_size: int = 10
    worker_outbox_batch_size: int = 20
    worker_id: str | None = None
    worker_shutdown_grace_seconds: float = 20.0
    # Test-only delay after a lease is committed. Production leaves this at 0.
    worker_test_pause_seconds: float = 0.0

    # Morning price LLM parse concurrency cap
    morning_price_llm_concurrency: int = 4

    # Jev / TypeSafe supplier-message classifier. Not a value of LLM_PROVIDER.
    jev_enabled: bool = False
    jev_shadow_mode: bool = True
    jev_api_key: str | None = None
    jev_api_base_url: str = "https://api.typesafe.ai"
    jev_model: str = "jev-1.14.0"
    jev_timeout_seconds: float = 3.0
    jev_max_retries: int = 1
    jev_max_candidates: int = 20
    jev_cache_ttl_seconds: int = 86400
    jev_price_threshold: Decimal = Decimal("0.95")
    jev_bind_threshold: Decimal = Decimal("0.95")
    jev_bind_margin: Decimal = Decimal("0.20")
    jev_fallback_to_existing_llm: bool = True
    # Circuit breaker: open after N consecutive provider errors, probe after cooldown.
    jev_breaker_failure_streak: int = 5
    jev_breaker_cooldown_seconds: float = 60.0
    # Cap on concurrent provider HTTP calls (single-line and batch chunks).
    jev_max_concurrency: int = 3
    # Max lines per batch fan-out request; larger replies are chunked.
    jev_batch_max_lines: int = 15

    @staticmethod
    def _parse_csv_chat_ids(raw: str | None) -> list[int]:
        raw = (raw or "").strip()
        if not raw:
            return []
        result: list[int] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            result.append(int(part))
        return result

    @property
    def price_publish_chat_id_list(self) -> list[int]:
        """Parse CSV of chat ids for approved price list publication."""
        return self._parse_csv_chat_ids(self.price_publish_chat_ids)

    @property
    def price_approval_chat_id_list(self) -> list[int]:
        """Chats notified for price draft approval.

        Prefers ``PRICE_APPROVAL_CHAT_IDS`` (CSV, supports several approvers);
        falls back to the legacy single ``PRICE_APPROVAL_CHAT_ID``, then to
        ``ADMIN_ALERT_CHAT_ID`` if neither is set. Draft notify also adds
        owners with ``dm_ok`` (see ``resolve_price_draft_destinations``).
        """
        csv_ids = self._parse_csv_chat_ids(self.price_approval_chat_ids)
        if csv_ids:
            return csv_ids
        if self.price_approval_chat_id is not None:
            return [self.price_approval_chat_id]
        if self.admin_alert_chat_id is not None:
            return [self.admin_alert_chat_id]
        return []

    @field_validator("jev_price_threshold", "jev_bind_threshold", "jev_bind_margin", mode="before")
    @classmethod
    def _coerce_jev_unit(cls, value: object) -> object:
        if value is None or value == "":
            return value
        return Decimal(str(value))

    @field_validator("jev_price_threshold", "jev_bind_threshold", "jev_bind_margin")
    @classmethod
    def _validate_jev_unit(cls, value: Decimal) -> Decimal:
        if value < 0 or value > 1:
            raise ValueError("Jev thresholds and bind margin must be between 0 and 1")
        return value

    @field_validator("jev_timeout_seconds")
    @classmethod
    def _validate_jev_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("JEV_TIMEOUT_SECONDS must be positive")
        return value

    @field_validator("jev_max_retries")
    @classmethod
    def _validate_jev_retries(cls, value: int) -> int:
        if value < 0:
            raise ValueError("JEV_MAX_RETRIES must be >= 0")
        return value

    @field_validator("jev_breaker_failure_streak", "jev_max_concurrency", "jev_batch_max_lines")
    @classmethod
    def _validate_jev_positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Jev breaker streak, concurrency and batch lines must be >= 1")
        return value

    @field_validator("jev_breaker_cooldown_seconds")
    @classmethod
    def _validate_jev_cooldown(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("JEV_BREAKER_COOLDOWN_SECONDS must be positive")
        return value

    @field_validator("jev_max_candidates", "jev_cache_ttl_seconds")
    @classmethod
    def _validate_jev_positive_ints(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Jev candidate cap and cache TTL must be positive")
        return value

    @model_validator(mode="after")
    def _validate_jev_when_enabled(self) -> "Settings":
        if not self.jev_enabled:
            return self
        if not (self.jev_api_key or "").strip():
            raise ValueError("JEV_API_KEY is required when JEV_ENABLED=true")
        if not (self.jev_model or "").strip():
            raise ValueError("JEV_MODEL must not be empty when JEV_ENABLED=true")
        base = (self.jev_api_base_url or "").strip()
        parsed = urlparse(base)
        local_http = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
        if parsed.scheme != "https" and not local_http:
            raise ValueError("JEV_API_BASE_URL must use HTTPS")
        return self

    @field_validator("supplier_price_min_rub", "supplier_price_max_rub", mode="before")
    @classmethod
    def _coerce_supplier_price_bounds(cls, value: object) -> object:
        if value is None or value == "":
            return value
        return Decimal(str(value))

    @field_validator("default_markup", mode="before")
    @classmethod
    def _coerce_default_markup(cls, value: object) -> object:
        if value is None or value == "":
            return Decimal("500")
        return value

    @field_validator("telegram_webhook_secret_token")
    @classmethod
    def _validate_telegram_secret_token(cls, value: str) -> str:
        if not _TELEGRAM_SECRET_TOKEN_RE.fullmatch(value):
            raise ValueError(
                "TELEGRAM_WEBHOOK_SECRET_TOKEN must match "
                r"^[A-Za-z0-9_-]{1,256}$ (Telegram setWebhook secret_token)"
            )
        return value

    @field_validator("confidence_threshold", "supplier_bind_llm_threshold")
    @classmethod
    def _validate_unit_interval(cls, value: float) -> float:
        if not 0.0 < value <= 1.0:
            raise ValueError("confidence thresholds must be in (0, 1]")
        return value

    @field_validator("supplier_reply_max_age_hours", "supplier_bind_session_ttl_hours")
    @classmethod
    def _validate_positive_hours(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("hour-based supplier settings must be positive")
        return value

    @field_validator("supplier_correction_window_minutes")
    @classmethod
    def _validate_correction_window(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("SUPPLIER_CORRECTION_WINDOW_MINUTES must be positive when set")
        return value

    @field_validator("llm_billing_reminder_day")
    @classmethod
    def _validate_llm_billing_reminder_day(cls, value: int) -> int:
        if not 1 <= value <= 28:
            raise ValueError(
                "LLM_BILLING_REMINDER_DAY must be between 1 and 28 inclusive; "
                "APScheduler does not shift the cron day to the last day of the month."
            )
        return value


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Call ``get_settings.cache_clear()`` in tests."""
    return Settings()  # type: ignore[call-arg]
