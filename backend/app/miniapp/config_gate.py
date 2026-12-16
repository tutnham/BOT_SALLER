"""Флаги мини-аппа. Читаются из настроек на каждый запрос, во фронтенде их нет."""

from __future__ import annotations

from typing import Any

from app.config import get_settings


def miniapp_enabled() -> bool:
    """Kill switch эксперимента: false => маршруты 403, транскрипт не пишется."""
    return bool(get_settings().miniapp_enabled)


def feature_flags() -> dict[str, Any]:
    settings = get_settings()
    return {
        # Prod: держать false; мини-апп читает только flags, не nav.pending.
        "supplier_rfq_enabled": settings.supplier_rfq_enabled,
        "price_list_instant_answer_enabled": settings.price_list_instant_answer_enabled,
        "auto_publish_first_valid_price": settings.auto_publish_first_valid_price,
        "channel_sku_price_projection_enabled": settings.channel_sku_price_projection_enabled,
        "channel_price_offer_enabled": settings.channel_price_offer_enabled,
        "manual_price_use_markup": settings.manual_price_use_markup,
        "supplier_bot_ingest_enabled": settings.supplier_bot_ingest_enabled,
        "supplier_bot_business_channel_enabled": settings.supplier_bot_business_channel_enabled,
        "miniapp_url_configured": bool(settings.miniapp_url),
    }
