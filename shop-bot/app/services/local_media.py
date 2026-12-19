"""Фото из мини-аппа лежит на диске. Ключ local:<sha256>, Telegram не нужен."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.config import get_settings

_MAX_BYTES = 8 * 1024 * 1024
_JPEG = b"\xff\xd8\xff"
_PNG = b"\x89PNG\r\n\x1a\n"


class PhotoError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def is_local_key(file_id: str) -> bool:
    if not file_id.startswith("local:"):
        return False
    digest = file_id.removeprefix("local:")
    return len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)


def local_path(file_id: str) -> Path:
    digest = file_id.removeprefix("local:")
    directory = Path(get_settings().media_dir)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{digest}.jpg"


def sniff_media_type(payload: bytes) -> str | None:
    if payload.startswith(_JPEG):
        return "image/jpeg"
    if payload.startswith(_PNG):
        return "image/png"
    if len(payload) >= 12 and payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return "image/webp"
    return None


def save_local_photo(payload: bytes) -> str:
    if not payload or len(payload) > _MAX_BYTES:
        raise PhotoError("bad_photo")
    if sniff_media_type(payload) is None:
        raise PhotoError("bad_photo")
    digest = hashlib.sha256(payload).hexdigest()
    path = local_path(f"local:{digest}")
    if not path.is_file():
        path.write_bytes(payload)
    return f"local:{digest}"
