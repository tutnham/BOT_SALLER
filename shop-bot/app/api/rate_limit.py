"""Лимит заказов в памяти процесса. Между репликами не делится."""

from __future__ import annotations

import time

_WINDOW_SECONDS = 60.0
_MAX_ORDERS = 10
_MAX_STAFF = 30
_hits: dict[int, list[float]] = {}
_staff_hits: dict[int, list[float]] = {}


def _evict_stale_keys(moment: float) -> None:
    stale = [
        key
        for key, stamps in _hits.items()
        if not stamps or moment - max(stamps) >= _WINDOW_SECONDS
    ]
    for key in stale:
        _hits.pop(key, None)


def allow_order(tg_id: int, now: float | None = None) -> bool:
    moment = time.monotonic() if now is None else now
    if len(_hits) > 5000:
        _evict_stale_keys(moment)
    fresh = [stamp for stamp in _hits.get(tg_id, []) if moment - stamp < _WINDOW_SECONDS]
    if len(fresh) >= _MAX_ORDERS:
        _hits[tg_id] = fresh
        return False
    fresh.append(moment)
    _hits[tg_id] = fresh
    return True


def allow_staff_write(tg_id: int, now: float | None = None) -> bool:
    moment = time.monotonic() if now is None else now
    if len(_staff_hits) > 5000:
        stale = [
            key
            for key, stamps in _staff_hits.items()
            if not stamps or moment - max(stamps) >= _WINDOW_SECONDS
        ]
        for key in stale:
            _staff_hits.pop(key, None)
    fresh = [stamp for stamp in _staff_hits.get(tg_id, []) if moment - stamp < _WINDOW_SECONDS]
    if len(fresh) >= _MAX_STAFF:
        _staff_hits[tg_id] = fresh
        return False
    fresh.append(moment)
    _staff_hits[tg_id] = fresh
    return True
