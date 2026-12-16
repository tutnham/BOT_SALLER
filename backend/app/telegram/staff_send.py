"""Доставка служебных ответов бота только сотруднику в клиентской группе."""

from __future__ import annotations

from typing import Any

from loguru import logger

from app.telegram.client import (
    TelegramClientProtocol,
    public_client_send_active,
)


async def delete_chat_message(
    telegram: TelegramClientProtocol,
    chat_id: int,
    message_id: int,
) -> None:
    try:
        await telegram.delete_message(chat_id, message_id)
    except Exception:
        logger.warning(
            "client group message delete failed chat_id={} message_id={}",
            chat_id,
            message_id,
        )


class StaffOnlyGroupClient:
    """In a client group, bot replies go only to the employee who asked."""

    def __init__(
        self,
        inner: TelegramClientProtocol,
        *,
        group_chat_id: int,
        receiver_user_id: int,
    ) -> None:
        self._inner = inner
        self._group_chat_id = int(group_chat_id)
        self._receiver_user_id = int(receiver_user_id)

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int:
        if (
            not public_client_send_active()
            and int(chat_id) == self._group_chat_id
            and kwargs.get("ephemeral_message_parameters") is None
        ):
            kwargs["ephemeral_message_parameters"] = {
                "receiver_user_id": self._receiver_user_id,
            }
        return await self._inner.send_message(chat_id, text, **kwargs)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        **kwargs: Any,
    ) -> None:
        ephemeral_id = kwargs.get("ephemeral_message_id")
        if (
            ephemeral_id
            and int(chat_id) == self._group_chat_id
            and not public_client_send_active()
        ):
            await self._inner.edit_message_text(
                chat_id,
                message_id,
                text,
                parse_mode=kwargs.get("parse_mode"),
                reply_markup=kwargs.get("reply_markup"),
                ephemeral_message_id=int(ephemeral_id),
                receiver_user_id=self._receiver_user_id,
            )
            return
        if int(chat_id) != self._group_chat_id or public_client_send_active():
            await self._inner.edit_message_text(chat_id, message_id, text, **kwargs)
            return
        await delete_chat_message(self._inner, int(chat_id), int(message_id))
        await self.send_message(
            chat_id,
            text,
            parse_mode=kwargs.get("parse_mode"),
            reply_markup=kwargs.get("reply_markup"),
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class StaffFeedbackCapture(StaffOnlyGroupClient):
    """Collect staff-visible lines for mini-app toast text."""

    def __init__(
        self,
        inner: TelegramClientProtocol,
        *,
        group_chat_id: int,
        receiver_user_id: int,
    ) -> None:
        super().__init__(
            inner,
            group_chat_id=group_chat_id,
            receiver_user_id=receiver_user_id,
        )
        self.staff_texts: list[str] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int:
        public = public_client_send_active()
        ephemeral = kwargs.get("ephemeral_message_parameters") is not None
        staff_only = (
            not public
            and int(chat_id) == self._group_chat_id
            and not ephemeral
        )
        message_id = await super().send_message(chat_id, text, **kwargs)
        if staff_only or ephemeral or int(chat_id) != self._group_chat_id:
            cleaned = text.strip()
            if cleaned and (not self.staff_texts or self.staff_texts[-1] != cleaned):
                self.staff_texts.append(cleaned)
        return message_id

    @property
    def last_staff_text(self) -> str | None:
        return self.staff_texts[-1] if self.staff_texts else None