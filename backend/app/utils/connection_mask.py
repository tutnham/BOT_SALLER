"""Хвост business_connection_id в текстах. Полное значение в логи не пишется."""

from __future__ import annotations


def mask_business_connection_id(value: str | None) -> str:
    if not value:
        return "—"
    return f"***{value[-4:]}"
