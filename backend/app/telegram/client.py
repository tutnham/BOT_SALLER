"""Telegram Bot API client — HTTP only, no MTProto (TECH DOC §5, §6)."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Protocol

import httpx
from loguru import logger

from app.config import get_settings
from app.telegram.throttle import throttle_send

TELEGRAM_API_BASE = "https://api.telegram.org"

MAX_ATTEMPTS = 4
_outbox_delivery: ContextVar[bool] = ContextVar("telegram_outbox_delivery", default=False)
_public_client_send: ContextVar[bool] = ContextVar("telegram_public_client_send", default=False)


def public_client_send_active() -> bool:
    """True while the current send is the price the client is allowed to see."""
    return _public_client_send.get()


@contextmanager
def public_client_send() -> Iterator[None]:
    """Keep this send visible to the whole client chat."""
    token = _public_client_send.set(True)
    try:
        yield
    finally:
        _public_client_send.reset(token)


@contextmanager
def outbox_delivery_context() -> Iterator[None]:
    """Outbox persists the transcript with its delivery state, not in the API hook."""
    token = _outbox_delivery.set(True)
    try:
        yield
    finally:
        _outbox_delivery.reset(token)


async def _record_direct_delivery_best_effort(
    *,
    chat_id: int,
    tg_message_id: int,
    text: str,
) -> None:
    """Telegram already accepted the message. A transcript failure must not resend it."""
    try:
        from app.services.client_transcript_service import record_direct_delivery

        await record_direct_delivery(
            chat_id=chat_id, tg_message_id=tg_message_id, text=text,
        )
    except Exception:
        logger.warning("direct delivery transcript skipped chat_id={}", chat_id)


class TelegramSendError(Exception):
    """Raised when Telegram Bot API returns non-ok response."""

    def __init__(self, description: str, *, status_code: int | None = None) -> None:
        super().__init__(description)
        self.description = description
        self.status_code = status_code


class TelegramClientProtocol(Protocol):
    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        business_connection_id: str | None = None,
        ephemeral_message_parameters: dict[str, Any] | None = None,
    ) -> int:
        """Send text message; return ``message_id`` (or ephemeral id when ``message_id`` is 0)."""
        ...

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        """Delete a message in a chat where the bot is allowed to."""
        ...

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        """Acknowledge callback query."""
        ...

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        ephemeral_message_id: int | None = None,
        receiver_user_id: int | None = None,
    ) -> None:
        """Edit existing message text. Ephemeral ids stay in the same staff bubble."""
        ...

    async def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        """Return chat info or None if not accessible."""
        ...

    async def set_my_commands(
        self,
        commands: list[dict[str, str]],
        *,
        scope: dict[str, Any] | None = None,
    ) -> None:
        """Register the slash-command menu for a chat or the default scope."""
        ...


class TelegramClient:
    """Async wrapper around Bot API methods used by Zakupki-Bot."""

    def __init__(
        self,
        *,
        bot_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        settings = get_settings()
        self._bot_token = bot_token or settings.telegram_bot_token
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=30.0)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def _request(
        self,
        method: str,
        payload: dict[str, Any],
        *,
        throttle_chat_id: int | None = None,
        success_ok: bool = True,
        return_result: bool = True,
    ) -> dict[str, Any] | None:
        """Post to Bot API with retries and flood-wait backoff.

        ``throttle_chat_id`` is used for sendMessage throttling; pure
        methods like answerCallbackQuery can pass None to skip it.
        """
        from app.services.telemetry import observe_http_async

        url = f"{TELEGRAM_API_BASE}/bot{self._bot_token}/{method}"
        if throttle_chat_id is not None:
            await throttle_send(throttle_chat_id)

        async with observe_http_async(f"telegram_{method}"):
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    response = await self._http.post(url, json=payload)
                except httpx.HTTPError as exc:
                    # sendMessage has no Telegram-side idempotency token. A lost
                    # response may already have delivered it: never retry blindly.
                    if method == "sendMessage" or attempt >= MAX_ATTEMPTS:
                        raise TelegramSendError(
                            f"transport_error:{type(exc).__name__}",
                            status_code=None,
                        ) from exc
                    await asyncio.sleep(min(3.0, 0.2 * (2 ** (attempt - 1))))
                    continue

                api_data: dict[str, Any]
                try:
                    raw = response.json()
                except ValueError:
                    api_data = {"ok": False, "description": "invalid_json_response"}
                else:
                    if isinstance(raw, dict):
                        api_data = raw
                    else:
                        api_data = {"ok": False, "description": "invalid_json_response"}

                if response.status_code == 200 and api_data.get("ok"):
                    if return_result:
                        result = api_data.get("result") or {}
                        if not isinstance(result, dict):
                            return {}
                        return result
                    return api_data

                retry_after = _extract_retry_after_seconds(api_data)
                can_retry = response.status_code == 429 or (
                    method != "sendMessage" and response.status_code in {500, 502, 503, 504}
                )
                if can_retry and attempt < MAX_ATTEMPTS:
                    base_wait = retry_after if retry_after is not None else 0.3 * (2 ** (attempt - 1))
                    await asyncio.sleep(min(8.0, base_wait + random.uniform(0.0, 0.15)))
                    continue

                description = api_data.get("description", response.text)
                logger.warning(
                    "Telegram {} failed chat_id={} status={} detail={}",
                    method,
                    payload.get("chat_id"),
                    response.status_code,
                    description,
                )
                raise TelegramSendError(str(description), status_code=response.status_code)

        raise TelegramSendError("telegram_request_failed")

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        business_connection_id: str | None = None,
        ephemeral_message_parameters: dict[str, Any] | None = None,
    ) -> int:
        """Send text message; return ``message_id``."""
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if business_connection_id is not None:
            payload["business_connection_id"] = business_connection_id
        if ephemeral_message_parameters is not None:
            payload["ephemeral_message_parameters"] = ephemeral_message_parameters
        result = await self._request("sendMessage", payload, throttle_chat_id=chat_id)
        if not isinstance(result, dict):
            raise TelegramSendError("telegram_empty_send_result")
        message_id = result.get("message_id")
        if message_id is not None and int(message_id) > 0:
            if (
                ephemeral_message_parameters is None
                and not _outbox_delivery.get()
                and business_connection_id is None
            ):
                await _record_direct_delivery_best_effort(
                    chat_id=chat_id, tg_message_id=int(message_id), text=text,
                )
            return int(message_id)
        ephemeral_id = result.get("ephemeral_message_id")
        if ephemeral_id is not None:
            return int(ephemeral_id)
        raise TelegramSendError("telegram_empty_send_result")

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        """Acknowledge callback query to stop the loading spinner."""
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            payload["text"] = text
        if show_alert:
            payload["show_alert"] = True
        try:
            await self._request(
                "answerCallbackQuery",
                payload,
                throttle_chat_id=None,
                return_result=False,
            )
        except TelegramSendError as exc:
            if _is_stale_callback_error(exc):
                logger.info(
                    "Stale callback query ignored id={} detail={}",
                    callback_query_id,
                    exc.description,
                )
                return
            raise

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        ephemeral_message_id: int | None = None,
        receiver_user_id: int | None = None,
    ) -> None:
        """Edit existing message text. Ephemeral ids stay in the same staff bubble."""
        if ephemeral_message_id is not None:
            if receiver_user_id is None:
                raise TelegramSendError("ephemeral_receiver_required")
            payload = {
                "chat_id": chat_id,
                "receiver_user_id": int(receiver_user_id),
                "ephemeral_message_id": int(ephemeral_message_id),
                "text": text,
            }
            if parse_mode is not None:
                payload["parse_mode"] = parse_mode
            if reply_markup is not None:
                payload["reply_markup"] = reply_markup
            await self._request(
                "editEphemeralMessageText",
                payload,
                throttle_chat_id=None,
                return_result=False,
            )
            return
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        await self._request(
            "editMessageText",
            payload,
            throttle_chat_id=None,
            return_result=False,
        )
        if not _outbox_delivery.get():
            await _record_direct_delivery_best_effort(
                chat_id=chat_id, tg_message_id=message_id, text=text,
            )

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        """deleteMessage. Failure is the caller's to handle."""
        await self._request(
            "deleteMessage",
            {"chat_id": chat_id, "message_id": message_id},
            throttle_chat_id=None,
            return_result=False,
        )

    async def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        """Return chat info or None if not accessible / not found."""
        try:
            result = await self._request(
                "getChat",
                {"chat_id": chat_id},
                throttle_chat_id=None,
            )
        except TelegramSendError as exc:
            if exc.status_code == 400 or "chat not found" in str(exc.description).lower():
                return None
            raise
        return result if isinstance(result, dict) else None

    async def set_chat_menu_button(
        self,
        *,
        url: str,
        text: str = "Мини-приложение",
        chat_id: int | None = None,
    ) -> dict[str, Any] | None:
        """setChatMenuButton: кнопка меню в личных чатах (или в одном) ведёт в мини-апп."""
        payload: dict[str, Any] = {
            "menu_button": {"type": "web_app", "text": text[:30], "web_app": {"url": url}}
        }
        if chat_id is not None:
            payload["chat_id"] = chat_id
        return await self._request(
            "setChatMenuButton",
            payload,
            throttle_chat_id=None,
            return_result=False,
        )

    async def reset_chat_menu_button(self, *, chat_id: int | None = None) -> dict[str, Any] | None:
        """setChatMenuButton с type=default — убирает web_app «Мини-приложение» у бота."""
        payload: dict[str, Any] = {"menu_button": {"type": "default"}}
        if chat_id is not None:
            payload["chat_id"] = chat_id
        return await self._request(
            "setChatMenuButton",
            payload,
            throttle_chat_id=None,
            return_result=False,
        )

    async def set_my_commands(
        self,
        commands: list[dict[str, str]],
        *,
        scope: dict[str, Any] | None = None,
    ) -> None:
        """setMyCommands. Network errors are logged and not raised."""
        payload: dict[str, Any] = {"commands": commands}
        if scope is not None:
            payload["scope"] = scope
        try:
            await self._request(
                "setMyCommands",
                payload,
                throttle_chat_id=None,
                return_result=False,
            )
        except TelegramSendError as exc:
            logger.warning("setMyCommands failed detail={}", exc.description)


def _is_stale_callback_error(exc: TelegramSendError) -> bool:
    description = (exc.description or "").lower()
    return (
        "query is too old" in description
        or "response timeout expired" in description
        or "query id is invalid" in description
    )


def is_business_peer_missing(exc: TelegramSendError) -> bool:
    """True when Bot API rejects send because the peer is outside the 24h window."""
    if exc.status_code != 400:
        return False
    description = (exc.description or "").lower()
    return "recently" in description or "business_peer_usage_missing" in description


def _extract_retry_after_seconds(payload: dict[str, Any]) -> float | None:
    params = payload.get("parameters")
    if not isinstance(params, dict):
        return None
    value = params.get("retry_after")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_client: TelegramClient | TelegramClientProtocol | None = None
_client_override: ContextVar[TelegramClientProtocol | None] = ContextVar(
    "telegram_client_override",
    default=None,
)


def get_telegram_client() -> TelegramClientProtocol:
    """Return shared Telegram client (lazy singleton)."""
    current = _client_override.get()
    if current is not None:
        return current
    global _client
    if _client is None:
        _client = TelegramClient()
    return _client


def push_telegram_client(client: TelegramClientProtocol) -> Token[TelegramClientProtocol | None]:
    """Per-task override. Does not touch the process-wide singleton."""
    return _client_override.set(client)


def reset_telegram_client(token: Token[TelegramClientProtocol | None]) -> None:
    _client_override.reset(token)


def set_telegram_client(
    client: TelegramClient | TelegramClientProtocol | None,
) -> None:
    """Override client (tests) or reset to lazy singleton."""
    global _client
    _client = client
