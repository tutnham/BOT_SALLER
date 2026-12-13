"""Тонкий клиент Bot API. Токен в URL не пишется в логи."""

from __future__ import annotations

from typing import Any

import httpx
from loguru import logger


class TelegramSendError(Exception):
    def __init__(self, description: str, *, status_code: int | None = None) -> None:
        super().__init__(description)
        self.description = description
        self.status_code = status_code


class TelegramClient:
    def __init__(self, token: str, http: httpx.AsyncClient | None = None) -> None:
        self._token = token
        self._http = http

    async def _request(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        client = self._http or httpx.AsyncClient(timeout=20)
        owns = self._http is None
        try:
            response = await client.post(
                f"https://api.telegram.org/bot{self._token}/{method}",
                json=payload or {},
            )
        finally:
            if owns:
                await client.aclose()
        try:
            body = response.json()
        except ValueError as exc:
            raise TelegramSendError("telegram_invalid_json", status_code=response.status_code) from exc
        if response.status_code >= 400 or not body.get("ok"):
            description = str(body.get("description") or response.status_code)
            logger.warning("Telegram {} failed status={} detail={}", method, response.status_code, description)
            raise TelegramSendError(description, status_code=response.status_code)
        return body.get("result")

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict | None = None,
    ) -> int:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        result = await self._request("sendMessage", payload)
        if not isinstance(result, dict) or not result.get("message_id"):
            raise TelegramSendError("telegram_empty_send_result")
        return int(result["message_id"])

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        await self._request("editMessageText", payload)

    async def answer_callback_query(
        self, callback_query_id: str, *, text: str | None = None
    ) -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        await self._request("answerCallbackQuery", payload)

    async def set_chat_menu_button(self, *, text: str, url: str) -> None:
        await self._request(
            "setChatMenuButton",
            {"menu_button": {"type": "web_app", "text": text, "web_app": {"url": url}}},
        )

    async def get_file_path(self, file_id: str) -> str:
        result = await self._request("getFile", {"file_id": file_id})
        if not isinstance(result, dict) or not result.get("file_path"):
            raise TelegramSendError("telegram_file_missing")
        return str(result["file_path"])

    async def download_file(self, file_path: str) -> bytes:
        client = self._http or httpx.AsyncClient(timeout=30)
        owns = self._http is None
        try:
            response = await client.get(
                f"https://api.telegram.org/file/bot{self._token}/{file_path}"
            )
        finally:
            if owns:
                await client.aclose()
        if response.status_code >= 400:
            raise TelegramSendError("telegram_file_download", status_code=response.status_code)
        return response.content
