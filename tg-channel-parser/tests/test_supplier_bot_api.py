"""Supplier-bot API auth and default-off pilot gate."""

from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.config import Settings, get_settings
from app.supplier_bot.service import (
    RunNotActiveError,
    ScenarioMismatchError,
    ScenarioTooLongError,
    SourceDisabledError,
    SourceNotApprovedError,
)
from tests.conftest import API_AUTH_TOKEN


@pytest.mark.asyncio
async def test_run_requires_bearer_token(client: AsyncClient) -> None:
    response = await client.post(
        "/internal/supplier-bot/runs", json={"source_key": "supplier_one"}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_pilot_is_disabled_by_default(client: AsyncClient) -> None:
    settings = get_settings()
    previous = settings.supplier_bot_pilot_enabled
    settings.supplier_bot_pilot_enabled = False
    try:
        response = await client.post(
            "/internal/supplier-bot/runs",
            json={"source_key": "supplier_one"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
    finally:
        settings.supplier_bot_pilot_enabled = previous
    assert response.status_code == 403
    assert response.json() == {"detail": "pilot_disabled"}


@pytest.mark.asyncio
async def test_file_endpoint_does_not_expose_files(client: AsyncClient) -> None:
    response = await client.get(
        "/internal/supplier-bot/files/1",
        headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "file_not_available"}


@pytest.mark.asyncio
async def test_cancel_unknown_run_is_not_found(client: AsyncClient) -> None:
    response = await client.post(
        f"/internal/supplier-bot/runs/{uuid4()}/cancel",
        headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "run_not_found"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        SourceDisabledError,
        SourceNotApprovedError,
        ScenarioMismatchError,
        ScenarioTooLongError,
    ],
)
async def test_create_conflict_errors_are_409(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise error()

    monkeypatch.setattr("app.api.routers.supplier_bot.create_run", fail)
    response = await client.post(
        "/internal/supplier-bot/runs",
        json={"source_key": "supplier_one"},
        headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
    )
    assert response.status_code == 409
    assert response.json() == {"detail": error.code}


@pytest.mark.asyncio
async def test_unrelated_integrity_error_is_not_conflict(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise IntegrityError("INSERT", {}, Exception("fk_supplier"))

    monkeypatch.setattr("app.api.routers.supplier_bot.create_run", fail)
    with pytest.raises(IntegrityError):
        await client.post(
            "/internal/supplier-bot/runs",
            json={"source_key": "supplier_one"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )


@pytest.mark.asyncio
async def test_cancel_terminal_run_is_conflict(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise RunNotActiveError()

    monkeypatch.setattr("app.api.routers.supplier_bot.cancel_run", fail)
    response = await client.post(
        f"/internal/supplier-bot/runs/{uuid4()}/cancel",
        headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "run_not_active"}


def test_poll_interval_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(
            database_url="postgresql+asyncpg://u:p@localhost/x",
            api_auth_token="test-token",
            supplier_bot_poll_interval_seconds=0,
        )
