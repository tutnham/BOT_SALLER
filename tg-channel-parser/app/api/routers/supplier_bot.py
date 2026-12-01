"""Internal supplier-bot pilot API. No MTProto calls in API process."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_api_token
from app.config import get_settings
from app.db.models import SupplierBotRun
from app.db.session import get_db
from app.supplier_bot.service import (
    ActionAlreadyAttemptedError,
    ActiveRunExistsError,
    LeaseLostError,
    PilotDisabledError,
    RunNotActiveError,
    RunNotFoundError,
    ScenarioMismatchError,
    ScenarioTooLongError,
    SourceDisabledError,
    SourceNotApprovedError,
    SourceNotFoundError,
    SupplierBotError,
    acknowledge_snapshot,
    cancel_run,
    create_run,
    list_snapshots,
)

router = APIRouter(
    prefix="/internal/supplier-bot",
    tags=["supplier-bot"],
    dependencies=[Depends(require_api_token)],
)


class RunCreate(BaseModel):
    source_key: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$")
    dry_run: bool = False


class RunOut(BaseModel):
    id: UUID
    source_id: int
    scenario_hash: str
    state: str
    dry_run: bool
    fence: int
    step_key: str | None
    deadline: datetime
    error_code: str | None
    operator_reason: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class SnapshotOut(BaseModel):
    id: int
    source_id: int
    run_id: UUID
    source_revision: str
    snapshot_json: dict[str, object]
    file_refs: list[dict[str, object]]
    delivery_state: str
    created_at: datetime

    model_config = {"from_attributes": True}


class SnapshotAck(BaseModel):
    source_revision: str = Field(min_length=1, max_length=256)


def _http_error(exc: SupplierBotError) -> HTTPException:
    if isinstance(exc, PilotDisabledError):
        return HTTPException(status_code=403, detail=exc.code)
    if isinstance(exc, SourceNotFoundError | RunNotFoundError):
        return HTTPException(status_code=404, detail=exc.code)
    if isinstance(
        exc,
        ActiveRunExistsError
        | SourceDisabledError
        | SourceNotApprovedError
        | ScenarioMismatchError
        | ScenarioTooLongError
        | RunNotActiveError
        | LeaseLostError
        | ActionAlreadyAttemptedError,
    ):
        return HTTPException(status_code=409, detail=exc.code)
    return HTTPException(status_code=500, detail="supplier_bot_internal_error")


@router.post("/runs", response_model=RunOut, status_code=201)
async def start_run(
    payload: RunCreate,
    session: AsyncSession = Depends(get_db),
) -> RunOut:
    settings = get_settings()
    try:
        run = await create_run(
            session,
            source_key=payload.source_key,
            dry_run=payload.dry_run,
            timeout_seconds=settings.supplier_bot_run_timeout_seconds,
            max_actions=settings.supplier_bot_max_actions,
            pilot_enabled=settings.supplier_bot_pilot_enabled,
        )
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return RunOut.model_validate(run)


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
async def cancel_existing_run(
    run_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> RunOut:
    try:
        run = await cancel_run(session, run_id=run_id)
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return RunOut.model_validate(run)


@router.get("/runs/{run_id}", response_model=RunOut)
async def get_run(
    run_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> RunOut:
    run = await session.get(SupplierBotRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return RunOut.model_validate(run)


@router.get("/snapshots", response_model=list[SnapshotOut])
async def get_snapshots(
    source_key: str = Query(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$"),
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_db),
) -> list[SnapshotOut]:
    rows = await list_snapshots(
        session,
        source_key=source_key,
        after_id=after,
        limit=limit,
    )
    await session.commit()
    return [SnapshotOut.model_validate(row) for row in rows]


@router.post("/snapshots/ack")
async def ack_snapshot(
    payload: SnapshotAck,
    source_key: str = Query(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$"),
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    acknowledged = await acknowledge_snapshot(
        session,
        source_key=source_key,
        source_revision=payload.source_revision,
        now=datetime.now(UTC),
    )
    await session.commit()
    if not acknowledged:
        raise HTTPException(status_code=404, detail="snapshot_not_found")
    return {"acknowledged": True}


@router.get("/files/{file_id}")
async def get_file(file_id: str) -> None:
    raise HTTPException(status_code=404, detail="file_not_available")
