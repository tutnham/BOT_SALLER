"""Права аккаунта и отправка прайса без живого Telegram."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.mtproto.channel_publish import ChannelPublishError, run_channel_publish


class _Client:
    def __init__(self, *, status: str = "owner", can_post: bool | None = None) -> None:
        self.status = status
        self.can_post = can_post
        self.sent: list[tuple[int, str]] = []

    async def get_chat(self, ref: int | str) -> SimpleNamespace:
        return SimpleNamespace(id=-100555, title="Прайс", type=SimpleNamespace(value="channel"))

    async def get_me(self) -> SimpleNamespace:
        return SimpleNamespace(id=7)

    async def get_chat_member(self, chat_id: int, user_id: int) -> SimpleNamespace:
        privileges = None
        if self.can_post is not None:
            privileges = SimpleNamespace(can_post_messages=self.can_post)
        return SimpleNamespace(status=SimpleNamespace(name=self.status), privileges=privileges)

    async def send_message(self, chat_id: int, text: str, parse_mode: object = None) -> SimpleNamespace:
        self.sent.append((chat_id, text))
        return SimpleNamespace(id=42)


@pytest.mark.asyncio
async def test_owner_can_send() -> None:
    client = _Client()
    result = await run_channel_publish(client, ref="-100555", text="<b>1</b>")
    assert result["chat_id"] == -100555
    assert result["message_id"] == 42
    assert client.sent == [(-100555, "<b>1</b>")]


@pytest.mark.asyncio
async def test_member_without_post_right_is_rejected() -> None:
    client = _Client(status="administrator", can_post=False)
    with pytest.raises(ChannelPublishError, match="not_admin"):
        await run_channel_publish(client, ref="@price", text=None)
