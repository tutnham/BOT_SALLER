"""Pyrogram handlers for broadcast-feed peers. Group 1, separate from channels."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from pyrogram import filters
from pyrogram.handlers import (
    DeletedMessagesHandler,
    EditedMessageHandler,
    MessageHandler,
)

from app.config import Settings, get_settings
from app.db.session import get_session_factory
from app.services.heartbeat_service import touch_feed_state
from app.supplier_bot.feed_collect import NoSend, collect_once, remember_message
from app.supplier_bot.feed_service import (
    find_source_by_peer,
    load_feed_peers,
    record_source_error,
)

FEED_HANDLER_GROUP = 1


def build_feed_handlers(peer_ids: list[int]) -> list[Any]:
    if not peer_ids:
        return []
    chat_filter: list[int | str] = list(peer_ids)
    return [
        MessageHandler(_on_feed_message, filters.chat(chat_filter)),
        EditedMessageHandler(_on_feed_message, filters.chat(chat_filter)),
        DeletedMessagesHandler(_on_feed_deleted, filters.chat(chat_filter)),
    ]


async def _on_feed_message(_client: Any, message: Any) -> None:
    if not get_settings().supplier_bot_feed_enabled:
        return
    await _remember(_client, message, deleted=False)


async def _on_feed_deleted(_client: Any, messages: Any) -> None:
    if not get_settings().supplier_bot_feed_enabled:
        return
    for message in messages or []:
        await _remember(_client, message, deleted=True)


async def _remember(client: Any, message: Any, *, deleted: bool) -> None:
    chat = getattr(message, "chat", None)
    peer_id = getattr(chat, "id", None)
    if peer_id is None:
        return
    factory = get_session_factory()
    try:
        async with factory() as session:
            source = await find_source_by_peer(session, int(peer_id))
            if source is None:
                return
            await remember_message(
                NoSend(client),
                session,
                source,
                message,
                datetime.now(UTC),
                deleted=deleted,
            )
            await session.commit()
    except Exception as exc:
        logger.warning("feed message skipped error={}", type(exc).__name__)


async def _note_backoff(code: str) -> None:
    factory = get_session_factory()
    try:
        async with factory() as session:
            await touch_feed_state(
                session,
                instance_id=os.environ.get("HOSTNAME", "tg-runtime"),
                feed_state="backoff",
            )
            peers = await load_feed_peers(session)
            if peers:
                source = await find_source_by_peer(session, peers[0])
                if source is not None:
                    await record_source_error(session, source, code, datetime.now(UTC))
            await session.commit()
    except Exception as exc:
        logger.warning("feed backoff note failed error={}", type(exc).__name__)


async def run_feed_loop(client: Any, settings: Settings) -> None:
    if not settings.supplier_bot_feed_enabled:
        return
    factory = get_session_factory()
    handlers: list[Any] = []
    last_ids: frozenset[int] = frozenset()
    attempt = 0
    while get_settings().supplier_bot_feed_enabled:
        try:
            async with factory() as session:
                await collect_once(client, session, get_settings(), datetime.now(UTC))
                peer_ids = frozenset(await load_feed_peers(session))
                await session.commit()
            if peer_ids != last_ids:
                for old in handlers:
                    client.remove_handler(old, FEED_HANDLER_GROUP)
                handlers = build_feed_handlers(sorted(peer_ids))
                for handler in handlers:
                    client.add_handler(handler, FEED_HANDLER_GROUP)
                last_ids = peer_ids
                logger.info("feed peers={}", sorted(peer_ids))
            attempt = 0
        except Exception as exc:
            attempt += 1
            logger.warning("feed loop error={}", type(exc).__name__)
            await _note_backoff(type(exc).__name__)
            await asyncio.sleep(min(300, 2**attempt))
            continue
        await asyncio.sleep(get_settings().supplier_bot_poll_interval_seconds)
