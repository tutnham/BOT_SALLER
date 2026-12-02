"""Отчёты: существующий рендер текста бота, никакого нового SQL."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Query

from app.miniapp.deps import Owner, SessionDep
from app.miniapp.errors import bad_request
from app.services import purchase_report_service, report_service

router = APIRouter(prefix="/reports")


@router.get("/purchases")
async def purchases(
    _: Owner,
    session: SessionDep,
    period: str = Query(default="day", pattern="^(day|week)$"),
    on_day: date | None = Query(default=None),
) -> dict[str, Any]:
    return {
        "text": await purchase_report_service.build_purchase_report_telegram(
            session, period=period, on_day=on_day
        )
    }


@router.get("/{period}")
async def report(period: str, _: Owner, session: SessionDep) -> dict[str, Any]:
    """День/неделя — тот же текст, что присылает cron ежедневного отчёта."""
    if period not in ("day", "week"):
        bad_request("Период бывает день или неделя.")
    return {"text": await report_service.build_report(session, period=period)}
