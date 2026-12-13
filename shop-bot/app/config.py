"""Настройки shop-bot. Секреты только из окружения."""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
    )

    shop_bot_token: str = Field(min_length=1)
    database_url: str = Field(min_length=1)
    webhook_secret: str = Field(min_length=1)
    shop_staff_chat_id: int | None = None
    shop_owners_chat_id: int | None = None
    miniapp_url: str | None = None
    sync_interval_minutes: int = 30
    scheduler_enabled: bool = True
    sync_on_startup: bool = True
    tz: str = "Europe/Moscow"
    web_dir: str = ""
    media_dir: str = "data/media"
    photo_request_cooldown_hours: int = 24
    photo_wait_minutes: int = 15
    log_level: str = "INFO"

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        if value.startswith("postgres://"):
            value = "postgresql://" + value.removeprefix("postgres://")
        if value.startswith("postgresql://"):
            return "postgresql+asyncpg://" + value.removeprefix("postgresql://")
        if value.startswith("postgresql+psycopg://"):
            return "postgresql+asyncpg://" + value.removeprefix("postgresql+psycopg://")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
