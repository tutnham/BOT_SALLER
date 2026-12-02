"""Tests for POST /channels and DELETE /channels/{id}."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient

from app.db.models import (
    ParserChannel,
    ParserChannelStatus,
    ParserStatus,
    ParserTask,
    ParserTaskType,
)
from tests.conftest import API_AUTH_TOKEN


def _make_fake_session():
    class _Result:
        def __init__(self, rows: list[Any]) -> None:
            self._rows = rows

        def scalars(self) -> SimpleNamespace:
            return SimpleNamespace(all=lambda: list(self._rows))

        def scalar_one_or_none(self) -> Any:
            return self._rows[0] if self._rows else None

        def scalar_one(self) -> Any:
            return self._rows[0]

    class FakeSession:
        def __init__(self) -> None:
            self.channels: list[ParserChannel] = []
            self.tasks: list[ParserTask] = []
            self.posts: list[Any] = []
            self.commit_calls = 0
            self._next_id = 1

        async def execute(self, stmt: Any) -> _Result:
            if type(stmt).__name__ == "Delete":
                sql = str(stmt).lower()
                if "parser_posts" in sql or "parserpost" in sql:
                    self.posts.clear()
                elif "parser_tasks" in sql or "parser_task" in sql:
                    self.tasks.clear()
                return _Result([])
            sql = str(stmt).lower()
            if "parser_task" in sql:
                return _Result(self.tasks)
            if "parser_channels" in sql or "parserchannel" in sql:
                return _Result(self.channels)
            return _Result([])

        async def flush(self) -> None:
            for ch in self.channels:
                if ch.id is None:
                    ch.id = self._next_id
                    self._next_id += 1
            for task in self.tasks:
                if task.id is None:
                    task.id = self._next_id
                    self._next_id += 1

        async def commit(self) -> None:
            self.commit_calls += 1

        async def get(self, model, ident):
            rows = self.tasks if model is ParserTask else self.channels
            for row in rows:
                if row.id == ident:
                    return row
            return None

        async def close(self) -> None:
            return None

        def add(self, obj: Any) -> None:
            if isinstance(obj, ParserChannel):
                self.channels.append(obj)
            elif isinstance(obj, ParserTask):
                self.tasks.append(obj)

        async def delete(self, obj: Any) -> None:
            if isinstance(obj, ParserChannel) and obj in self.channels:
                self.channels.remove(obj)

    return FakeSession


@pytest.fixture
def fake_session():
    return _make_fake_session()


@pytest.mark.asyncio
async def test_create_channel_pending_and_task(client: AsyncClient, fake_session: Any) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.post(
            "/channels",
            json={"handle": "@supplier_prices"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "pending"
        assert data["username"] == "supplier_prices"

        assert len(session.channels) == 1
        assert session.channels[0].status == ParserChannelStatus.pending
        assert len(session.tasks) == 1
        assert session.tasks[0].task_type == ParserTaskType.resolve_channel
        assert session.commit_calls == 1
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_channel_stores_numeric_id(client: AsyncClient, fake_session: Any) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.post(
            "/channels",
            json={"handle": "-1001234567890"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 202
        data = response.json()
        assert data["channel_id"] is None
        assert data["username"] is None
        assert data["status"] == "pending"
        assert data["title"] == "-1001234567890"
        assert session.channels[0].channel_id is None
        assert session.tasks[0].task_type == ParserTaskType.resolve_channel
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_channel_rejects_garbage_handle(client: AsyncClient, fake_session: Any) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.post(
            "/channels",
            json={"handle": "!!!"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 422
        assert session.channels == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_delete_channel_removes_row(client: AsyncClient, fake_session: Any) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()
    session.channels.append(
        ParserChannel(
            id=1,
            channel_id=-1001234567890,
            username="supplier_prices",
            status=ParserChannelStatus.active,
            is_active=True,
        )
    )

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.delete(
            "/channels/1",
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 200
        assert session.channels == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_duplicate_pending_channel_returns_409(
    client: AsyncClient, fake_session: Any
) -> None:
    """A second pending channel with the same @username hits the unique index -> 409."""
    from sqlalchemy.exc import IntegrityError

    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()
    original_flush = session.flush
    # Emulate the partial unique index on pending usernames: only channels
    # flushed in previous requests count as "already registered".
    registered: dict[str, int] = {}

    async def flush_with_unique_pending() -> None:
        for channel in session.channels:
            if channel.username and channel.status == ParserChannelStatus.pending:
                key = channel.username.lower()
                owner = registered.get(key)
                if owner is not None and owner != id(channel):
                    raise IntegrityError(
                        "INSERT INTO parser_channels", {}, Exception("duplicate key")
                    )
        await original_flush()
        for channel in session.channels:
            if channel.username and channel.status == ParserChannelStatus.pending:
                registered[channel.username.lower()] = id(channel)

    session.flush = flush_with_unique_pending
    session._rollback_calls = 0

    async def rollback() -> None:
        session._rollback_calls += 1

    session.rollback = rollback

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        first = await client.post(
            "/channels",
            json={"handle": "@supplier_prices"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert first.status_code == 202

        second = await client.post(
            "/channels",
            json={"handle": "@Supplier_Prices"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert second.status_code == 409
        assert second.json()["detail"] == "pending_channel_username_exists"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_channel_requires_auth(client: AsyncClient) -> None:
    response = await client.post("/channels", json={"handle": "@supplier_prices"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_create_duplicate_active_channel_returns_409(
    client: AsyncClient, fake_session: Any
) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()
    session.channels.append(
        ParserChannel(
            id=3,
            channel_id=-100555,
            username="supplier_prices",
            title="Prices",
            status=ParserChannelStatus.active,
            is_active=True,
        )
    )

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.post(
            "/channels",
            json={"handle": "@supplier_prices"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "channel_already_active"
        assert len(session.channels) == 1
        assert len(session.tasks) == 0
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_delete_channel_removes_tasks_and_posts(
    client: AsyncClient, fake_session: Any
) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()
    session.channels.append(
        ParserChannel(
            id=1,
            channel_id=-1001,
            username="supplier_prices",
            status=ParserChannelStatus.pending,
            is_active=True,
        )
    )
    session.posts.append(SimpleNamespace(channel_id=-1001))
    session.tasks.append(
        ParserTask(
            id=11,
            post_id=None,
            channel_id=1,
            task_type=ParserTaskType.resolve_channel,
            status=ParserStatus.new,
            max_attempts=5,
        )
    )

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.delete(
            "/channels/1",
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 200
        assert session.channels == []
        assert session.posts == []
        assert session.tasks == []
    finally:
        app.dependency_overrides.clear()


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {API_AUTH_TOKEN}"}


@pytest.mark.asyncio
async def test_backfill_enqueues_once_for_active_channel(
    client: AsyncClient, fake_session: Any
) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()
    session.channels.append(
        ParserChannel(
            id=4,
            channel_id=-1001722834216,
            title="LINKTECH",
            status=ParserChannelStatus.active,
            is_active=True,
        )
    )

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        first = await client.post(
            "/channels/backfill",
            json={"channel_id": -1001722834216},
            headers=_auth(),
        )
        second = await client.post(
            "/channels/backfill",
            json={"channel_id": -1001722834216},
            headers=_auth(),
        )
        assert first.status_code == 202
        assert second.status_code == 202
        assert first.json()["task_id"] == second.json()["task_id"]
        assert first.json()["status"] == "new"
        backfills = [
            task for task in session.tasks if task.task_type == ParserTaskType.backfill_channel
        ]
        assert len(backfills) == 1
        assert backfills[0].channel_id == 4

        status = await client.get(f"/channels/backfill/{first.json()['task_id']}", headers=_auth())
        assert status.status_code == 200
        assert status.json()["status"] == "new"
        assert status.json()["channel_id"] == -1001722834216
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_backfill_rejects_unknown_and_pending(
    client: AsyncClient, fake_session: Any
) -> None:
    from app.api.main import app
    from app.db.session import get_db

    session = fake_session()
    session.channels.append(
        ParserChannel(
            id=5,
            channel_id=-1001,
            status=ParserChannelStatus.pending,
            is_active=True,
        )
    )

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        missing = await client.post(
            "/channels/backfill",
            json={"channel_id": -1001722834216},
            headers=_auth(),
        )
        pending = await client.post(
            "/channels/backfill",
            json={"channel_id": -1001},
            headers=_auth(),
        )
        assert missing.status_code == 404
        assert missing.json()["detail"] == "channel_not_found"
        assert pending.status_code == 409
        assert pending.json()["detail"] == "channel_not_active"
        assert session.tasks == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reactivate_without_purpose_keeps_monitoring(
    client: AsyncClient, fake_session: Any
) -> None:
    """OPS-013: повторный POST без purpose не превращает monitoring в прайс-канал."""
    from app.api.main import app
    from app.db.models import ParserChannelPurpose
    from app.db.session import get_db

    session = fake_session()
    session.channels.append(
        ParserChannel(
            id=7,
            channel_id=-100777,
            username="watch",
            title="Watch",
            purpose=ParserChannelPurpose.monitoring,
            status=ParserChannelStatus.failed,
            is_active=False,
        )
    )

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = await client.post(
            "/channels",
            json={"handle": "@watch"},
            headers={"Authorization": f"Bearer {API_AUTH_TOKEN}"},
        )
        assert response.status_code == 202
        assert response.json()["purpose"] == "monitoring"
        assert session.channels[0].purpose == ParserChannelPurpose.monitoring
        assert session.channels[0].is_active is True
    finally:
        app.dependency_overrides.clear()
