"""Internal supplier-bot pilot API. No MTProto calls in API process."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_api_token
from app.config import get_settings
from app.db.models import SupplierBotOutbox, SupplierBotRun, SupplierBotSource
from app.db.session import get_db
from app.supplier_bot.feed_collect import byte_cap, safe_ext, storage_key
from app.supplier_bot.feed_service import (
    create_feed_source,
    feed_state_view,
    get_feed_source,
    list_feed_sources,
    patch_feed_source,
    request_peer_resolve,
    request_snapshot,
)
from app.supplier_bot.service import (
    ActionAlreadyAttemptedError,
    ActiveRunExistsError,
    DuplicateSourceError,
    FeedDisabledError,
    FeedExecutorForbiddenError,
    LeaseLostError,
    PeerUnresolvedError,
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
        | ActionAlreadyAttemptedError
        | FeedExecutorForbiddenError
        | FeedDisabledError
        | PeerUnresolvedError
        | DuplicateSourceError,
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
async def get_file(
    file_id: str,
    session: AsyncSession = Depends(get_db),
) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{64}", file_id):
        raise HTTPException(status_code=404, detail="file_not_available")
    result = await session.execute(
        select(SupplierBotOutbox.file_refs).where(
            SupplierBotOutbox.file_refs.contains([{"file_id": file_id}])
        )
    )
    match: dict[str, Any] | None = None
    for refs in result.scalars().all():
        for item in refs or []:
            if isinstance(item, dict) and item.get("file_id") == file_id:
                match = item
                break
        if match is not None:
            break
    if match is None:
        raise HTTPException(status_code=404, detail="file_not_available")
    settings = get_settings()
    size = int(match.get("size_bytes") or 0)
    if size > byte_cap(settings):
        raise HTTPException(status_code=404, detail="file_not_available")
    ext = safe_ext(str(match.get("ext") or "bin"))
    root = settings.media_local_path
    from pathlib import Path

    base = Path(root).resolve()
    path = (base / storage_key(file_id, ext)).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise HTTPException(status_code=404, detail="file_not_available")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=f"{file_id}.{ext}",
        content_disposition_type="attachment",
    )


_KEY = r"^[a-z0-9][a-z0-9_.-]{0,127}$"


class FeedSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_key: str = Field(pattern=_KEY)
    bot_username: str | None = None
    bot_peer_id: int | None = None
    backend_supplier_id: int = Field(gt=0)
    scenario_version: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    feed: dict[str, Any]
    consent_ref: str = Field(default="operator", max_length=256)
    approved_by: str = Field(min_length=1, max_length=128)
    approved_at: datetime
    enabled: bool = False

    @field_validator("consent_ref")
    @classmethod
    def consent_or_operator(cls, value: str) -> str:
        return value.strip() or "operator"

    @field_validator("approved_by")
    @classmethod
    def not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("blank")
        return stripped


class FeedSourcePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    backend_supplier_id: int | None = Field(default=None, gt=0)
    feed: dict[str, Any] | None = None
    scenario_version: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_.-]{0,63}$"
    )
    archive: bool | None = None


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_key: str = Field(pattern=_KEY)
    business_date: date | None = None
    force: bool = False


def _source_payload(source: SupplierBotSource) -> dict[str, Any]:
    raw = source.scenario_json if isinstance(source.scenario_json, dict) else {}
    feed = raw.get("feed")
    return {
        "source_key": source.source_key,
        "backend_supplier_id": source.backend_supplier_id,
        "bot_username": source.bot_username,
        "bot_peer_id": source.bot_peer_id,
        "bot_title": source.bot_title,
        "peer_kind": source.peer_kind,
        "peer_resolve_state": source.peer_resolve_state,
        "peer_resolve_error": source.peer_resolve_error,
        "feed_mode": source.feed_mode,
        "enabled": source.enabled,
        "archived_at": source.archived_at.isoformat() if source.archived_at else None,
        "scenario_version": source.scenario_version,
        "scenario_hash": source.scenario_hash,
        "feed": feed,
        "consent_ref": source.consent_ref,
        "approved_by": source.approved_by,
        "approved_at": source.approved_at.isoformat(),
        "error_count": source.error_count,
        "last_error_code": source.last_error_code,
    }


@router.post("/sources", status_code=201)
async def create_source(
    payload: FeedSourceCreate,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    try:
        source = await create_feed_source(
            session,
            source_key=payload.source_key,
            bot_username=payload.bot_username,
            bot_peer_id=payload.bot_peer_id,
            backend_supplier_id=payload.backend_supplier_id,
            scenario_version=payload.scenario_version,
            feed_raw=payload.feed,
            consent_ref=payload.consent_ref,
            approved_by=payload.approved_by,
            approved_at=payload.approved_at,
            enabled=payload.enabled,
            settings=settings,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return _source_payload(source)


@router.get("/sources")
async def list_sources(
    session: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = await list_feed_sources(session)
    await session.commit()
    return [_source_payload(row) for row in rows]


@router.get("/sources/{source_key}")
async def read_source(
    source_key: str,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        source = await get_feed_source(session, source_key)
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return _source_payload(source)


@router.patch("/sources/{source_key}")
async def update_source(
    source_key: str,
    payload: FeedSourcePatch,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    try:
        source = await patch_feed_source(
            session,
            source_key=source_key,
            enabled=payload.enabled,
            backend_supplier_id=payload.backend_supplier_id,
            feed_raw=payload.feed,
            scenario_version=payload.scenario_version,
            archive=payload.archive,
            settings=settings,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return _source_payload(source)


@router.post("/sources/{source_key}/resolve-peer", status_code=202)
async def resolve_source_peer(
    source_key: str,
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    try:
        source = await request_peer_resolve(session, source_key)
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return {"source_key": source.source_key, "peer_resolve_state": source.peer_resolve_state}


@router.post("/feed/snapshot")
async def build_snapshot_now(
    payload: SnapshotRequest,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    settings = get_settings()
    try:
        status, row = await request_snapshot(
            session,
            source_key=payload.source_key,
            business_date=payload.business_date,
            force=payload.force,
            feed_enabled=settings.supplier_bot_feed_enabled,
            now=datetime.now(UTC),
        )
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    if status == "ready" and row is not None:
        return JSONResponse(
            status_code=200,
            content={
                "status": "ready",
                "source_revision": row.source_revision,
                "snapshot_id": row.id,
            },
        )
    return JSONResponse(status_code=202, content={"status": "pending"})


@router.get("/feed/state")
async def read_feed_state(
    source_key: str = Query(pattern=_KEY),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    try:
        payload = await feed_state_view(
            session,
            source_key=source_key,
            feed_enabled=settings.supplier_bot_feed_enabled,
            now=datetime.now(UTC),
        )
    except SupplierBotError as exc:
        raise _http_error(exc) from exc
    await session.commit()
    return payload
