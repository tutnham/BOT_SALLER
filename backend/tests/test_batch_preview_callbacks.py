import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RequestBatchStatus, TelegramOutbox
from app.handlers.batch_callbacks import handle_batch_callback, send_batch_preview
from app.llm.client import set_llm_client
from app.services.batch_request_service import (
    BatchNotEditableError,
    cancel_batch,
    create_draft_batch,
)
from app.services.parser_diagnostics import price_lookup_miss_counts
from tests.conftest import MockTelegramClient


@pytest.mark.asyncio
async def test_preview_unauthorized_employee(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
) -> None:
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="14 128GB Yellow\n14 256GB Yellow",
    )
    telegram = MockTelegramClient()
    result = await handle_batch_callback(
        db_session,
        {
            "id": "cb1",
            "from": {"id": 999999999},
            "message": {"chat": {"id": seed_client_group.chat_id, "type": "supergroup"}},
            "data": f"batch:confirm:{batch.id}:{batch.version}",
        },
        telegram=telegram,
    )
    assert result == "ignored"


@pytest.mark.asyncio
async def test_cancel_rejects_after_closed(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
) -> None:
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="14 128GB Yellow\n14 256GB Yellow",
    )
    await cancel_batch(db_session, batch=batch, expected_version=batch.version)
    with pytest.raises(BatchNotEditableError):
        await cancel_batch(db_session, batch=batch, expected_version=batch.version)
    assert batch.status == RequestBatchStatus.cancelled.value


@pytest.mark.asyncio
async def test_send_preview(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
) -> None:
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="14 128GB Yellow\n14 256GB Yellow",
    )
    telegram = MockTelegramClient()
    await send_batch_preview(
        db_session,
        batch_id=batch.id,
        chat_id=seed_client_group.chat_id,
        telegram=telegram,
    )
    assert telegram.sent
    assert "Заявка-пакет" in telegram.sent[0][1]


@pytest.mark.asyncio
async def test_confirm_miss_records_lookup_counter(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    mock_llm,
    rfq_off: None,
) -> None:
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 16 128GB Blue",
    )
    telegram = MockTelegramClient()
    set_llm_client(mock_llm)
    try:
        result = await handle_batch_callback(
            db_session,
            {
                "id": "cb-miss-1",
                "from": {"id": seed_employee.telegram_id},
                "message": {"chat": {"id": seed_client_group.chat_id, "type": "supergroup"}},
                "data": f"batch:confirm:{batch.id}:{batch.version}",
            },
            telegram=telegram,
        )
    finally:
        set_llm_client(None)

    assert result == "ok"
    client_lines = [
        text for chat, text, _m in telegram.sent if chat == seed_client_group.chat_id
    ]
    assert "Цены в прайсе нет" in client_lines
    assert all("Причина:" not in text for text in client_lines)
    assert any(
        "Цена в прайсе не найдена" in text and chat != seed_client_group.chat_id
        for chat, text, _m in telegram.sent
    )
    counts = await price_lookup_miss_counts(db_session)
    assert counts["no_approved_price_list"] == 1
    assert any("[ALERT]" in text for _chat, text, _m in telegram.sent)


@pytest.mark.asyncio
async def test_confirm_low_confidence_still_publishes_price_list(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    mock_llm,
    rfq_off: None,
) -> None:
    from tests.test_price_list_instant_answer import _approved_draft

    await _approved_draft(db_session)
    batch = await create_draft_batch(
        db_session,
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="iPhone 15 256GB Black",
    )
    for request in batch.requests:
        request.normalization_confidence = 0.1
    await db_session.flush()
    telegram = MockTelegramClient()
    set_llm_client(mock_llm)
    try:
        result = await handle_batch_callback(
            db_session,
            {
                "id": "cb-low-conf",
                "from": {"id": seed_employee.telegram_id},
                "message": {"chat": {"id": seed_client_group.chat_id, "type": "supergroup"}},
                "data": f"batch:confirm:{batch.id}:{batch.version}",
            },
            telegram=telegram,
        )
    finally:
        set_llm_client(None)

    assert result == "ok"
    rows = (
        await db_session.scalars(
            select(TelegramOutbox).where(TelegramOutbox.kind == "client_price")
        )
    ).all()
    assert len(rows) == 1
