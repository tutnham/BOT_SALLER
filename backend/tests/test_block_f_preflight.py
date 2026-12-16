"""Block F preflight checks for the supported database and schema."""

from __future__ import annotations

import json

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.revision import EXPECTED_ALEMBIC_REVISION
from scripts import block_f_preflight as preflight


@pytest.mark.asyncio
async def test_preflight_rejects_sqlite(monkeypatch, capsys) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(preflight, "get_session_factory", lambda: factory)
    try:
        code = await preflight._main()
    finally:
        await engine.dispose()

    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["dialect"] == "sqlite"
    assert payload["issues"] == ["PostgreSQL required; got sqlite"]


@pytest.mark.asyncio
async def test_preflight_passes_on_postgres_schema(engine, monkeypatch, capsys) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(preflight, "get_session_factory", lambda: factory)

    code = await preflight._main()

    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["issues"] == []
    assert payload["alembic_revision"] == EXPECTED_ALEMBIC_REVISION
    assert payload["expected_revision"] == EXPECTED_ALEMBIC_REVISION
