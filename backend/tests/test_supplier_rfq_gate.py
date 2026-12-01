"""Жёсткая и мягкая остановка RFQ-рассылки при выключенном SUPPLIER_RFQ_ENABLED."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    MessageKind,
    MessageOut,
    MessageSendStatus,
    TelegramOutbox,
    TelegramOutboxStatus,
)
from app.scheduler import build_job_specs
from app.services.batch_request_service import confirm_batch, create_draft_batch
from app.services.outbox_service import (
    enqueue_telegram_message,
    process_outbox_batch,
)
from app.services.supplier_delivery import deliver, rfq_disabled
from app.services.supplier_rfq_batch_service import send_grouped_rfq_for_batch
from tests.conftest import MockTelegramClient


def test_rfq_disabled_blocks_rfq_kinds(rfq_off: None) -> None:
    assert rfq_disabled(MessageKind.ask)
    assert rfq_disabled(MessageKind.bargain)
    assert rfq_disabled(MessageKind.recheck)


def test_rfq_enabled_allows_all_kinds() -> None:
    # conftest включает SUPPLIER_RFQ_ENABLED=true: ничего не блокируется.
    assert not rfq_disabled(MessageKind.ask)
    assert not rfq_disabled(MessageKind.bargain)
    assert not rfq_disabled(MessageKind.recheck)


@pytest.mark.asyncio
async def test_deliver_marks_rfq_failed_without_sending(
    db_session: AsyncSession,
    seed_suppliers: list,
    rfq_off: None,
    mock_telegram: MockTelegramClient,
) -> None:
    supplier = seed_suppliers[0]
    outbound = await deliver(
        db_session,
        mock_telegram,
        supplier_id=supplier.id,
        chat_id=int(supplier.telegram_id),
        text="Уточните цену",
        kind=MessageKind.ask,
        request_id=None,
    )

    assert outbound.send_status == MessageSendStatus.failed.value
    assert outbound.error_text == "rfq_disabled"
    assert outbound.tg_message_id is None
    assert mock_telegram.sent == []


@pytest.mark.asyncio
async def test_outbox_row_killed_when_rfq_off(
    db_session: AsyncSession,
    seed_suppliers: list,
    rfq_off: None,
    mock_telegram: MockTelegramClient,
) -> None:
    supplier = seed_suppliers[0]
    outbound, is_new = await enqueue_telegram_message(
        db_session,
        dedupe_key="ask:gate-test",
        chat_id=int(supplier.telegram_id),
        text="Уточните цену",
        kind=MessageKind.ask,
        request_id=None,
        supplier_id=supplier.id,
    )
    assert is_new

    sent = await process_outbox_batch(
        db_session, worker_id="t-rfq-off", telegram=mock_telegram
    )

    assert sent == 0
    assert mock_telegram.sent == []
    row = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.dedupe_key == "ask:gate-test")
        )
    ).one()
    assert row.status == TelegramOutboxStatus.dead.value
    assert row.last_error == "rfq_disabled"
    refreshed = await db_session.get(MessageOut, outbound.id)
    assert refreshed is not None
    assert refreshed.send_status == MessageSendStatus.failed.value
    assert refreshed.error_text == "rfq_disabled"


def test_scheduler_omits_recheck_when_rfq_off(rfq_off: None) -> None:
    specs = build_job_specs(get_settings())

    assert "recheck-due" not in [spec.name for spec in specs]


def test_scheduler_keeps_recheck_when_rfq_on() -> None:
    specs = build_job_specs(get_settings())

    assert "recheck-due" in [spec.name for spec in specs]


@pytest.mark.asyncio
async def test_batch_rfq_sends_nothing_when_rfq_off(
    db_session: AsyncSession,
    rfq_off: None,
    seed_employee,
    seed_client_group,
    mock_telegram: MockTelegramClient,
) -> None:
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
    )
    await confirm_batch(
        db_session, batch=batch, expected_version=batch.version, telegram=mock_telegram
    )
    sent = await send_grouped_rfq_for_batch(
        db_session, batch=batch, telegram=mock_telegram
    )

    assert sent == 0
    assert mock_telegram.sent == []
    assert (
        await db_session.scalars(
            select(TelegramOutbox).where(
                TelegramOutbox.kind.in_(
                    [
                        MessageKind.ask.value,
                        MessageKind.bargain.value,
                        MessageKind.recheck.value,
                    ]
                )
            )
        )
    ).all() == []
