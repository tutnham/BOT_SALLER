"""Block F: when nightly retention may delete rows."""

from __future__ import annotations

from app.config import Settings


def retention_live_deletes_enabled(settings: Settings) -> bool:
    return settings.scheduler_enabled and not settings.retention_dry_run