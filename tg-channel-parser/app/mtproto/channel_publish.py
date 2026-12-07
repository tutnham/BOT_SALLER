"""Проверка прав и отправка сообщения единственным MTProto-клиентом."""

from __future__ import annotations

from typing import Any


class ChannelPublishError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _status_name(member: Any) -> str:
    status = getattr(member, "status", None)
    name = getattr(status, "name", None) or getattr(status, "value", None) or status
    return str(name or "").lower()


def _chat_kind(chat: Any) -> str:
    kind = getattr(chat, "type", None)
    value = getattr(kind, "value", None) or kind
    return str(value or "").lower()


def _can_post(member: Any) -> bool:
    name = _status_name(member)
    if name not in {"owner", "administrator"}:
        return False
    if name == "administrator":
        privileges = getattr(member, "privileges", None)
        if privileges is not None and getattr(privileges, "can_post_messages", None) is False:
            return False
    return True


def _ref(raw: str) -> int | str:
    text = raw.strip()
    if text.lstrip("-").isdigit():
        return int(text)
    return text.lstrip("@")


async def run_channel_publish(client: Any, *, ref: str, text: str | None) -> dict[str, Any]:
    """Вернуть chat_id и title. Если text задан — отправить его в канал."""
    from app.mtproto.flood_wait import with_flood_wait

    chat = await with_flood_wait(lambda: client.get_chat(_ref(ref)))
    kind = _chat_kind(chat)
    if kind not in {"channel", "supergroup"}:
        raise ChannelPublishError("not_channel")
    me = await with_flood_wait(lambda: client.get_me())
    member = await with_flood_wait(lambda: client.get_chat_member(chat.id, me.id))
    if not _can_post(member):
        raise ChannelPublishError("not_admin")
    message_id = None
    if text:
        try:
            from pyrogram.enums import ParseMode

            mode: Any = ParseMode.HTML
        except ImportError:
            mode = "html"
        sent = await with_flood_wait(
            lambda: client.send_message(chat.id, text, parse_mode=mode)
        )
        message_id = int(getattr(sent, "id", 0) or 0)
        if message_id <= 0:
            raise ChannelPublishError("send_failed")
    title = str(getattr(chat, "title", None) or getattr(chat, "username", None) or chat.id)
    return {"chat_id": int(chat.id), "title": title, "message_id": message_id}
