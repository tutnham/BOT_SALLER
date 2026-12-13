"""Лимит заказов в памяти процесса. Между репликами не делится."""

from __future__ import annotations

import time

_WINDOW_SECONDS = 60.0
_MAX_ORDERS = 10
_hits: dict[int, list[float]] = {}


def allow_order(tg_id: int, now: float | None = None) -> bool:
    moment = time.monotonic() if now is None else now
    fresh = [stamp for stamp in _hits.get(tg_id, []) if moment - stamp < _WINDOW_SECONDS]
    if len(fresh) >= _MAX_ORDERS:
        _hits[tg_id] = fresh
        return False
    fresh.append(moment)
    _hits[tg_id] = fresh
    return True
