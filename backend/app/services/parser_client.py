"""HTTP client for tg-channel-parser microservice (TECH DOC §9.5.1)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import httpx
from loguru import logger
from pydantic import AliasChoices, BaseModel, Field, ValidationError

from app.config import get_settings

_client: httpx.AsyncClient | None = None
DEFAULT_POSTS_PAGE_SIZE = 100
MAX_POSTS_PAGE_SIZE = 500
# B3: предохранитель от бесконечной пагинации (зацикленный cursor / дефект парсера)
MAX_POSTS_PAGES = 200
MANUAL_CHANNEL_HISTORY_LIMIT = 3


def get_parser_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=get_settings().parser_timeout_seconds)
    return _client


class ParserClientError(Exception):
    """Parser API unavailable, auth failure, or invalid response."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        detail: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        # Keep the old message/code contract for bot callers, expose HTTP semantics
        # separately. Never carry raw response bodies or transport URLs to the UI.
        self.status_code = status_code
        self.detail = public_error_detail(detail)
        self.details = details


_PUBLIC_ERROR_DETAILS = frozenset({
    "channel_not_found", "channel_not_active", "channel_already_active",
    "channel_id_exists", "pending_channel_username_exists", "pending_channel_id_exists",
    "task_not_found", "not_found", "source_not_found", "source_disabled",
    "source_not_approved", "active_run_exists", "scenario_mismatch", "scenario_too_long",
    "run_not_found", "run_not_active", "lease_lost", "action_already_attempted",
    "feed_source_has_no_executor", "feed_disabled", "peer_unresolved", "source_conflict",
    "supplier_bot_internal_error", "pilot_disabled",
})


def public_error_detail(value: Any) -> str | None:
    """Only known protocol reason codes, never arbitrary upstream text/credentials."""
    return value if isinstance(value, str) and value in _PUBLIC_ERROR_DETAILS else None


def _ready_details(payload: Any) -> dict[str, Any]:
    """Allowlisted operational readiness fields (no free-text exception messages)."""
    if not isinstance(payload, dict):
        return {"status": "unknown"}
    result: dict[str, Any] = {}
    for key, allowed in {
        "status": {"ok", "not_ready", "unreachable", "unknown", "no_runtime"},
        "db": {"ok", "error"},
        "schema": {"ok", "mismatch"},
    }.items():
        value = payload.get(key)
        if isinstance(value, str) and value in allowed:
            result[key] = value
    result.setdefault("status", "unknown")
    reasons = payload.get("reasons")
    if isinstance(reasons, list):
        result["reasons"] = [r for r in reasons if isinstance(r, str) and r in {
            "database", "schema", "runtime",
        }]
    result["stale"] = payload.get("stale") is True or "runtime" in result.get("reasons", [])
    if payload.get("error_text"):
        result["error_text"] = public_error_detail(payload["error_text"]) or "parser_not_ready"
    return result


class ParserPost(BaseModel):
    """Single post from GET /posts (envelope-tolerant field names)."""

    post_id: int = Field(validation_alias=AliasChoices("post_id", "id"))
    message_id: int | None = None
    post_date: datetime
    raw_text: str | None = None
    message_link: str | None = None


class ParserChannel(BaseModel):
    """Channel from GET /channels."""

    id: int
    channel_id: int | None = None
    username: str | None = None
    title: str | None = None
    purpose: str = "supplier_price_source"
    status: str = "active"
    is_active: bool = True
    error_text: str | None = None

    model_config = {"from_attributes": True}


def _base_url() -> str:
    settings = get_settings()
    base = (settings.parser_api_url or "").rstrip("/")
    if not base:
        raise ParserClientError("parser_api_url_missing")
    return base


def _headers() -> dict[str, str]:
    token = get_settings().parser_api_token
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def classify_parser_error(exc: BaseException) -> str:
    """Стабильный токен причины для алертов и экрана «Парсер».

    Пустой PARSER_API_TOKEN учитываем только на 401: иначе транспортная ошибка
    или 5xx выглядели бы как проблема секрета.
    """
    settings = get_settings()
    message = str(exc)
    if not (settings.parser_api_url or "").strip():
        return "url_missing"
    if "parser_transport_error" in message or "parser_no_response" in message:
        return "unreachable"
    if "parser_http_401" in message or "parser_http_403" in message:
        if not (settings.parser_api_token or "").strip():
            return "token_missing"
        return "auth"
    if "parser_http_" in message:
        return "http_error"
    if "invalid" in message:
        return "bad_response"
    return "unknown"


async def _request(
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> Any:
    """Make a parser API request with retries. Returns JSON body (dict or list)."""
    from app.services.telemetry import observe_http_async, record_parser_error

    operation = f"parser_{method.lower()}"
    base = _base_url()
    client = http_client or get_parser_http_client()

    response: httpx.Response | None = None
    async with observe_http_async(operation):
        for attempt in range(1, 4):
            try:
                if method == "GET":
                    response = await client.get(
                        f"{base}{path}",
                        params=params,
                        headers=_headers(),
                    )
                elif method == "POST":
                    response = await client.post(
                        f"{base}{path}",
                        json=json_body,
                        headers=_headers(),
                    )
                elif method == "DELETE":
                    response = await client.delete(
                        f"{base}{path}",
                        headers=_headers(),
                    )
                elif method == "PATCH":
                    response = await client.patch(
                        f"{base}{path}",
                        json=json_body,
                        headers=_headers(),
                    )
                else:
                    raise ParserClientError(f"unsupported_method:{method}")
            except httpx.HTTPError as exc:
                if attempt == 3:
                    record_parser_error()
                    raise ParserClientError(f"parser_transport_error:{exc}") from exc
                await asyncio.sleep(0.2 * (2 ** (attempt - 1)))
                continue
            if response.status_code < 500:
                break
            if attempt < 3:
                await asyncio.sleep(0.2 * (2 ** (attempt - 1)))

    if response is None:
        # C6: явное исключение вместо assert (python -O)
        raise ParserClientError("parser_no_response")
    if response.status_code >= 400:
        record_parser_error()
        code = None
        if response.status_code in {404, 405} and (
            "/clicks" in path or "/buttons" in path or "/collects" in path
        ):
            code = "clicks_transport_missing"
        try:
            error_body = response.json()
        except ValueError:
            error_body = None
        detail = error_body.get("detail") if isinstance(error_body, dict) else None
        raise ParserClientError(
            f"parser_http_{response.status_code}",
            code=code,
            status_code=response.status_code,
            detail=detail,
            details=_ready_details(error_body) if path == "/ready" else None,
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise ParserClientError("parser_invalid_json") from exc

    if not isinstance(payload, dict | list):
        raise ParserClientError("parser_invalid_json")
    return payload


def _extract_list(payload: Any, *, keys: tuple[str, ...] = ("items", "posts", "results")) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise ParserClientError("invalid_list_envelope")


def _extract_posts_page(payload: Any) -> tuple[list[Any], str | None]:
    """Return raw post dicts and optional next_cursor from paginated or legacy payloads."""
    if isinstance(payload, list):
        return payload, None
    if isinstance(payload, dict):
        items = payload.get("items")
        if isinstance(items, list):
            next_cursor = payload.get("next_cursor")
            if next_cursor is not None and not isinstance(next_cursor, str):
                raise ParserClientError("invalid_posts_envelope")
            return items, next_cursor if next_cursor else None
        return _extract_list(payload), None
    raise ParserClientError("invalid_posts_envelope")


def _validate_posts(raw_items: list[Any], *, channel_id: int) -> list[ParserPost]:
    posts: list[ParserPost] = []
    for item in raw_items:
        if not isinstance(item, dict):
            logger.warning("Skipping non-object parser post for channel_id={}", channel_id)
            continue
        try:
            posts.append(ParserPost.model_validate(item))
        except ValidationError:
            logger.warning("Skipping invalid parser post for channel_id={}", channel_id)
    return posts


async def iter_posts(
    *,
    channel_id: int,
    from_: datetime | None,
    content_type: str = "text",
    http_client: httpx.AsyncClient | None = None,
    page_size: int = DEFAULT_POSTS_PAGE_SIZE,
) -> AsyncIterator[list[ParserPost]]:
    """Stream parser posts page-by-page (bounded memory)."""
    cursor: str | None = None
    limit = min(max(page_size, 1), MAX_POSTS_PAGE_SIZE)
    seen_cursors: set[str] = set()
    pages = 0

    while True:
        pages += 1
        if pages > MAX_POSTS_PAGES:
            raise ParserClientError("parser_pagination_limit_exceeded")
        params: dict[str, str] = {
            "channel_id": str(channel_id),
            "content_type": content_type,
            "limit": str(limit),
        }
        if from_ is not None:
            params["from"] = from_.isoformat()
        if cursor is not None:
            params["cursor"] = cursor

        payload = await _request(
            "GET",
            "/posts",
            params=params,
            http_client=http_client,
        )
        raw_items, next_cursor = _extract_posts_page(payload)
        page = _validate_posts(raw_items, channel_id=channel_id)
        if page:
            yield page
        if not next_cursor:
            break
        if next_cursor in seen_cursors:
            # Парсер вернул уже виденный cursor — иначе цикл никогда не завершится
            raise ParserClientError("parser_pagination_cursor_loop")
        seen_cursors.add(next_cursor)
        cursor = next_cursor


async def get_latest_posts(
    *,
    channel_id: int,
    latest: int = MANUAL_CHANNEL_HISTORY_LIMIT,
    http_client: httpx.AsyncClient | None = None,
) -> list[ParserPost]:
    """Fetch the newest ``latest`` posts for a channel (all content types)."""
    bounded = min(max(int(latest), 1), MAX_POSTS_PAGE_SIZE)
    params = {"channel_id": str(channel_id), "latest": str(bounded)}
    payload = await _request(
        "GET",
        "/posts",
        params=params,
        http_client=http_client,
    )
    raw_items, _ = _extract_posts_page(payload)
    return _validate_posts(raw_items, channel_id=channel_id)


async def get_posts(
    *,
    channel_id: int,
    from_: datetime | None,
    content_type: str = "text",
    http_client: httpx.AsyncClient | None = None,
) -> list[ParserPost]:
    """Fetch text posts for a supplier channel from the parser service."""
    all_posts: list[ParserPost] = []
    async for page in iter_posts(
        channel_id=channel_id,
        from_=from_,
        content_type=content_type,
        http_client=http_client,
    ):
        all_posts.extend(page)
    return all_posts


async def list_channels(
    http_client: httpx.AsyncClient | None = None,
) -> list[ParserChannel]:
    """Return all registered parser channels."""
    payload = await _request("GET", "/channels", http_client=http_client)
    raw_items = _extract_list(payload)
    channels: list[ParserChannel] = []
    for item in raw_items:
        if not isinstance(item, dict):
            logger.warning("Skipping non-object parser channel")
            continue
        try:
            channels.append(ParserChannel.model_validate(item))
        except ValidationError as exc:
            logger.warning("Skipping invalid parser channel: {}", exc)
    return channels


async def add_channel(
    handle: str,
    *,
    purpose: str = "supplier_price_source",
    http_client: httpx.AsyncClient | None = None,
) -> ParserChannel:
    """Register a channel in the parser; it will be resolved asynchronously."""
    payload = await _request(
        "POST",
        "/channels",
        json_body={"handle": handle, "purpose": purpose},
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_channel_response")
    try:
        return ParserChannel.model_validate(payload)
    except ValidationError as exc:
        raise ParserClientError(f"parser_invalid_channel_response:{exc}") from exc


async def delete_channel(
    channel_id: int,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Delete a parser registry row and its posts/tasks (not a Telegram ID)."""
    await _request("DELETE", f"/channels/{channel_id}", http_client=http_client)


class ParserBackfill(BaseModel):
    task_id: int
    status: str
    channel_id: int
    error_text: str | None = None


async def enqueue_channel_backfill(
    channel_id: int,
    *,
    history_limit: int | None = MANUAL_CHANNEL_HISTORY_LIMIT,
    full_history: bool = False,
    http_client: httpx.AsyncClient | None = None,
) -> ParserBackfill:
    """Ask tg-runtime to pull channel history. Does not run MTProto here."""
    effective_limit = 0 if full_history else history_limit
    payload = await _request(
        "POST",
        "/channels/backfill",
        json_body={"channel_id": channel_id, "history_limit": effective_limit},
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_backfill_response")
    try:
        return ParserBackfill.model_validate(payload)
    except ValidationError as exc:
        raise ParserClientError(f"parser_invalid_backfill_response:{exc}") from exc


async def fetch_channel_backfill(
    task_id: int,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> ParserBackfill:
    payload = await _request(
        "GET",
        f"/channels/backfill/{task_id}",
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_backfill_response")
    try:
        return ParserBackfill.model_validate(payload)
    except ValidationError as exc:
        raise ParserClientError(f"parser_invalid_backfill_response:{exc}") from exc


async def sync_channel_history(
    channel_id: int,
    *,
    history_limit: int | None = MANUAL_CHANNEL_HISTORY_LIMIT,
    full_history: bool = False,
    timeout: float = 90.0,
    poll_seconds: float = 2.0,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Enqueue backfill and wait until the runtime finishes or the wait expires."""
    started = asyncio.get_running_loop().time()
    task = await enqueue_channel_backfill(
        channel_id,
        history_limit=history_limit,
        full_history=full_history,
        http_client=http_client,
    )
    while task.status in {"new", "processing"}:
        if asyncio.get_running_loop().time() - started >= timeout:
            return task.status
        await asyncio.sleep(poll_seconds)
        task = await fetch_channel_backfill(task.task_id, http_client=http_client)
    return task.status


async def fetch_parser_ready(
    *,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Short-timeout readiness probe for morning-price dependency status."""
    try:
        payload = await _request("GET", "/ready", http_client=http_client)
    except ParserClientError as exc:
        details = dict(exc.details or {"status": classify_parser_error(exc)})
        if exc.status_code is not None:
            details["http_status"] = exc.status_code
        details.setdefault("error_text", exc.detail or classify_parser_error(exc))
        details.setdefault("stale", True)
        return False, details
    details = _ready_details(payload)
    return details["status"] == "ok", details


_BOT = "/internal/supplier-bot"


def _as_dict_list(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise ParserClientError("parser_invalid_json")
    return [row for row in payload if isinstance(row, dict)]


async def list_bot_sources(
    *,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    payload = await _request("GET", f"{_BOT}/sources", http_client=http_client)
    return _as_dict_list(payload)


async def get_bot_source(
    source_key: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "GET", f"{_BOT}/sources/{source_key}", http_client=http_client
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def create_bot_source(
    body: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "POST", f"{_BOT}/sources", json_body=body, http_client=http_client
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def patch_bot_source(
    source_key: str,
    body: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "PATCH",
        f"{_BOT}/sources/{source_key}",
        json_body=body,
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def resolve_bot_peer(
    source_key: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "POST",
        f"{_BOT}/sources/{source_key}/resolve-peer",
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def iter_bot_snapshots(
    *,
    source_key: str,
    after: int = 0,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    payload = await _request(
        "GET",
        f"{_BOT}/snapshots",
        params={"source_key": source_key, "after": str(after), "limit": "100"},
        http_client=http_client,
    )
    return _as_dict_list(payload)


async def ack_bot_snapshot(
    *,
    source_key: str,
    source_revision: str,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    await _request(
        "POST",
        f"{_BOT}/snapshots/ack",
        params={"source_key": source_key},
        json_body={"source_revision": source_revision},
        http_client=http_client,
    )


async def request_feed_snapshot(
    *,
    source_key: str,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "POST",
        f"{_BOT}/feed/snapshot",
        json_body={"source_key": source_key, "force": False},
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def get_feed_state(
    source_key: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "GET",
        f"{_BOT}/feed/state",
        params={"source_key": source_key},
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def get_bot_buttons(
    source_key: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    payload = await _request(
        "GET", f"{_BOT}/sources/{source_key}/buttons", http_client=http_client
    )
    if isinstance(payload, dict) and isinstance(payload.get("buttons"), list):
        return [row for row in payload["buttons"] if isinstance(row, dict)]
    return _as_dict_list(payload)


async def post_bot_click(
    body: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "POST", f"{_BOT}/clicks", json_body=body, http_client=http_client
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def get_bot_collect(
    collect_request_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "GET", f"{_BOT}/collects/{collect_request_id}", http_client=http_client
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload


async def _wait_publish_task(task_id: int, *, timeout_s: float) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        payload = await _request("GET", f"/publish/tasks/{task_id}")
        if not isinstance(payload, dict):
            raise ParserClientError("parser_invalid_json")
        if payload.get("status") in {"processed", "failed"}:
            return payload
        if asyncio.get_running_loop().time() >= deadline:
            raise ParserClientError("parser_publish_timeout")
        await asyncio.sleep(0.4)


async def wait_publish_check(ref: str) -> dict[str, Any]:
    """Поставить проверку прав аккаунта парсера и дождаться результата."""
    created = await _request("POST", "/publish/checks", json_body={"ref": ref})
    if not isinstance(created, dict) or created.get("task_id") is None:
        raise ParserClientError("parser_invalid_json")
    return await _wait_publish_task(int(created["task_id"]), timeout_s=20)


async def send_price_as_userbot(
    chat_id: int, text: str, *, dedupe_key: str | None = None
) -> int:
    """Отправить HTML прайса от MTProto-аккаунта. Повтор с тем же ключом не дублирует пост."""
    created = await _request(
        "POST",
        "/publish/messages",
        json_body={"chat_id": chat_id, "text": text, "dedupe_key": dedupe_key},
    )
    if not isinstance(created, dict) or created.get("task_id") is None:
        raise ParserClientError("parser_invalid_json")
    result = await _wait_publish_task(int(created["task_id"]), timeout_s=40)
    if result.get("status") != "processed" or not result.get("message_id"):
        raise ParserClientError(str(result.get("error") or "publish_failed"))
    return int(result["message_id"])


async def cancel_bot_collect(
    collect_request_id: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    payload = await _request(
        "POST",
        f"{_BOT}/clicks/{collect_request_id}/cancel",
        http_client=http_client,
    )
    if not isinstance(payload, dict):
        raise ParserClientError("parser_invalid_json")
    return payload
