"""Сериализация ответов мини-аппа. Деньги — только строки, никогда float."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.db.models import ClientGroupMessage, Deal, Quote, Request


def money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def stamp(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


_SECRET_KEY_MARKERS = ("token", "secret", "password", "session_string", "api_id", "api_hash")


def scrub_secrets(value: Any) -> Any:
    """Зачистка полей-кредов из сырого ответа парсера: на экране их быть не должно."""
    if isinstance(value, dict):
        return {
            key: scrub_secrets(item)
            for key, item in value.items()
            if not any(marker in str(key).lower() for marker in _SECRET_KEY_MARKERS)
        }
    if isinstance(value, list):
        return [scrub_secrets(item) for item in value]
    return value


def request_row(request: Request, *, client_price: Decimal | None = None) -> dict[str, Any]:
    from app.handlers.admin_menu import _request_status_label

    return {
        "id": request.id,
        "status": request.status.value,
        "status_label": _request_status_label(request.status),
        "source_text": request.source_text,
        "group_chat_id": request.group_chat_id,
        "employee_id": request.employee_id,
        "requested_qty": request.requested_qty,
        "price_state": request.price_state,
        "client_price": money(client_price),
        "recheck_at": stamp(request.recheck_at),
        "created_at": stamp(request.created_at),
        "updated_at": stamp(request.updated_at),
    }


def quote_row(quote: Quote) -> dict[str, Any]:
    # Отношение читаем только если оно уже загружено: ленивый доступ в async сессии бросает.
    supplier = quote.__dict__.get("supplier")
    return {
        "id": quote.id,
        "supplier_id": quote.supplier_id,
        "supplier_name": getattr(supplier, "name", None),
        "price_initial": money(quote.price_initial),
        "price_bargain": money(quote.price_bargain),
        "markup_rub": money(quote.markup_rub),
        "price_final": money(quote.price_final),
        "qty": quote.qty,
        "available": quote.available,
        "condition": quote.condition,
        "source": quote.source.value,
        "confidence": quote.confidence,
        "observed_at": stamp(quote.observed_at),
    }


def deal_row(deal: Deal) -> dict[str, Any]:
    return {
        "id": deal.id,
        "request_id": deal.request_id,
        "chosen_supplier_id": deal.chosen_supplier_id,
        "final_price": money(deal.final_price),
        "client_unit_price": money(deal.client_unit_price),
        "purchased_qty": deal.purchased_qty,
        "outcome": None if deal.outcome is None else deal.outcome.value,
        "closed_at": stamp(deal.closed_at),
    }


def transcript_row(row: ClientGroupMessage) -> dict[str, Any]:
    return {
        "id": row.id,
        "chat_id": row.chat_id,
        "direction": row.direction,
        "from_telegram_id": row.from_telegram_id,
        "actor_telegram_id": row.actor_telegram_id,
        "text": row.text,
        "sent_at": stamp(row.sent_at),
        "delivered": row.tg_message_id is not None,
    }
