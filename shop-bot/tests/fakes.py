from app.telegram.client import TelegramSendError


class FakeTelegram:
    def __init__(self, *, fail_chats: set[int] | None = None) -> None:
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.callbacks: list[tuple[str, str | None]] = []
        self.fail_chats = fail_chats or set()

    async def send_message(self, chat_id: int, text: str, *, reply_markup: dict | None = None) -> int:
        if chat_id in self.fail_chats:
            raise TelegramSendError("staff down")
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return len(self.sent)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, *, reply_markup: dict | None = None
    ) -> None:
        self.edits.append(
            {"chat_id": chat_id, "message_id": message_id, "text": text, "reply_markup": reply_markup}
        )

    async def answer_callback_query(self, callback_query_id: str, *, text: str | None = None) -> None:
        self.callbacks.append((callback_query_id, text))

    async def get_file_path(self, file_id: str) -> str:
        return f"photos/{file_id}.jpg"

    async def download_file(self, file_path: str) -> bytes:
        return b"\xff\xd8\xff" + file_path.encode()
