"""Draft item editing: existing MiniApp fixtures, isolated DB runner only."""

from __future__ import annotations

from collections.abc import Generator
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    Employee,
    Quote,
    Request,
    RequestBatch,
    RequestBatchStatus,
    RequestPriceSelection,
    RequestPriceState,
    RequestStatus,
    TelegramOutbox,
)
from app.db.unit_of_work import caller_owns_transaction
from app.llm.client import set_llm_client
from app.parsers.canonical_sku import NORMALIZER_VERSION
from app.services import batch_request_service as batches
from app.services import supplier_rfq_batch_service
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    OWNER_TG_ID,
    Spy,
    login,
    make_quote,
    make_request,
    miniapp_client,  # noqa: F401
    spy_through,
)

_KNOWN = "iPhone 17 Pro 512GB Black 3 шт"
_UNKNOWN = "неизвестная позиция"


@pytest.fixture(autouse=True)
def _mock_normalization_and_guard_delivery(
    monkeypatch: pytest.MonkeyPatch, mock_llm, mock_telegram
) -> Generator[None, None, None]:
    # Even with both publication/RFQ flags enabled, editing is normalization only.
    monkeypatch.setenv("SUPPLIER_RFQ_ENABLED", "true")
    monkeypatch.setenv("PRICE_LIST_INSTANT_ANSWER_ENABLED", "true")
    monkeypatch.setenv("CONFIDENCE_THRESHOLD", "0.75")
    get_settings.cache_clear()
    set_llm_client(mock_llm)
    spies = [
        Spy(False).install(monkeypatch, batches, "publish_price_list_price_safe"),
        Spy(False).install(monkeypatch, batches, "offer_channel_price_safe"),
        Spy(0).install(
            monkeypatch, supplier_rfq_batch_service, "send_grouped_rfq_for_batch"
        ),
    ]
    try:
        yield
        assert all(not spy.calls for spy in spies)
        assert mock_telegram.sent == []
    finally:
        set_llm_client(None)
        get_settings.cache_clear()


async def _draft(
    session: AsyncSession,
    employee_id: int,
    source_text: str = f"{_UNKNOWN}\n{_UNKNOWN}",
) -> RequestBatch:
    # Existing batches remain editable by their employee without a group assignment.
    batch = await batches.create_draft_batch(
        session,
        employee_id=employee_id,
        group_chat_id=-1001234567890,
        source_text=source_text,
    )
    await session.commit()  # Seed data must survive an endpoint rollback.
    return batch


async def _snapshot(session: AsyncSession, batch_id: int) -> dict[str, Any]:
    # Raw column reads bypass identity-map caching after an HTTP rollback/refresh.
    batch = (
        await session.execute(
            select(RequestBatch.__table__).where(RequestBatch.id == batch_id)
        )
    ).mappings().one()
    items = (
        await session.execute(
            select(Request.__table__)
            .where(Request.batch_id == batch_id)
            .order_by(Request.id)
        )
    ).mappings().all()
    return {"batch": dict(batch), "items": [dict(row) for row in items]}


def _item_url(batch_id: int, request_id: int) -> str:
    return f"/miniapp/requests/batches/{batch_id}/items/{request_id}"


@pytest.mark.parametrize("actor", [EMPLOYEE_TG_ID, OWNER_TG_ID])
@pytest.mark.parametrize(
    "status", [RequestBatchStatus.draft, RequestBatchStatus.awaiting_confirmation]
)
async def test_edit_reuses_parser_updates_preview_and_preserves_sibling_money(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_owner,
    seed_suppliers,
    monkeypatch: pytest.MonkeyPatch,
    mock_llm,
    actor: int,
    status: RequestBatchStatus,
) -> None:
    batch = await _draft(db_session, seed_employee.id)
    sibling, item = sorted(batch.requests, key=lambda row: row.id)
    batch.status = status
    # Ensure source text/preview follow line_no, not insertion order or Request.id.
    sibling.line_no = 3
    sibling.price_state = RequestPriceState.published
    quote = await make_quote(
        db_session,
        request_id=sibling.id,
        supplier_id=seed_suppliers[0].id,
        price=Decimal("85000.25"),
    )
    selection = RequestPriceSelection(
        request_id=sibling.id,
        batch_id=batch.id,
        status="published",
        selection_version=1,
        selected_quote_id=quote.id,
        selected_supplier_id=seed_suppliers[0].id,
        purchase_unit_price=Decimal("85000.25"),
        client_unit_price=Decimal("92000.50"),
    )
    db_session.add(selection)
    await db_session.commit()
    batch_id, item_id, sibling_id, version = batch.id, item.id, sibling.id, batch.version
    before = await _snapshot(db_session, batch_id)
    await login(miniapp_client, actor)
    preview = await miniapp_client.get(f"/miniapp/requests/batches/{batch_id}")
    assert preview.json()["stats"] == {
        "recognized": 2, "needs_review": 2, "duplicates": 1,
    }
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    service = spy_through(monkeypatch, batches, "edit_draft_batch_item")
    locks = spy_through(monkeypatch, batches, "_lock_batch")
    commits = spy_through(monkeypatch, db_session, "commit")
    llm_calls = mock_llm.normalize_calls
    response = await miniapp_client.post(
        _item_url(batch_id, item_id),
        json={"version": version, "source_text": f" \r\n {_KNOWN} \r\n "},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(service.calls) == len(parser.calls) == len(locks.calls) == 1
    assert len(commits.calls) == 1
    assert not caller_owns_transaction.get()
    assert parser.calls[0]["args"][1].line_no == 2
    assert parser.calls[0]["args"][1].source_text == _KNOWN
    assert mock_llm.normalize_calls == llm_calls  # Deterministic confidence is enough.
    assert body["batch"]["version"] == version + 1
    assert body["batch"]["status"] == status.value
    assert body["stats"] == {"recognized": 2, "needs_review": 1, "duplicates": 0}
    assert [row["id"] for row in body["items"]] == [item_id, sibling_id]
    assert body["items"][0]["source_text"] == _KNOWN
    assert body["items"][0]["requested_qty"] == 3
    assert body["items"][0]["needs_review"] is False
    assert body["items"][1]["client_price"] == "92000.50"
    assert _KNOWN in body["bot_text"]
    after = await _snapshot(db_session, batch_id)
    assert after["items"][0] == before["items"][0]  # All sibling columns unchanged.
    saved = after["items"][1]
    assert saved["source_line"] == saved["source_text"] == _KNOWN
    assert saved["line_no"] == 2
    assert saved["canonical_sku_key"] == "v1|apple|iphone|17-pro|512|black|*|*"
    assert saved["normalizer_version"] == NORMALIZER_VERSION
    assert saved["normalization_confidence"] == pytest.approx(0.92)
    assert saved["normalized_json"]["qty"] == saved["requested_qty"] == 3
    assert saved["normalized_json"]["storage"] == "512GB"
    assert saved["normalized_json"]["category"] == "apple"
    for field in ("status", "price_state", "quote_deadline_at", "version", "employee_id"):
        assert saved[field] == before["items"][1][field]
    assert after["batch"]["source_text"] == f"{_KNOWN}\n{_UNKNOWN}"
    assert after["batch"]["items_unresolved"] == 1
    assert after["batch"]["items_total"] == 2
    reloaded = await miniapp_client.get(f"/miniapp/requests/batches/{batch_id}")
    assert reloaded.status_code == 200
    assert reloaded.json() == body
    await db_session.refresh(quote)
    await db_session.refresh(selection)
    assert quote.price_initial == Decimal("85000.25")
    assert isinstance(quote.price_initial, Decimal)
    assert selection.client_unit_price == Decimal("92000.50")
    assert isinstance(selection.client_unit_price, Decimal)
    for model, count in ((Quote, 1), (RequestPriceSelection, 1), (TelegramOutbox, 0)):
        assert await db_session.scalar(select(func.count()).select_from(model)) == count


@pytest.mark.parametrize(
    "source_text",
    ["", " \t\r\n ", "x" * 8001, f"{_KNOWN}\n{_KNOWN}", f"{_KNOWN}\r{_KNOWN}"],
    ids=["empty", "blank", "too-long", "two-lines", "two-cr-lines"],
)
async def test_invalid_line_is_422_without_changes(
    miniapp_client, db_session, seed_employee, monkeypatch, source_text  # noqa: F811
):
    batch = await _draft(db_session, seed_employee.id)
    batch_id, item_id, version = batch.id, batch.requests[0].id, batch.version
    before = await _snapshot(db_session, batch_id)
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        _item_url(batch_id, item_id),
        json={"version": version, "source_text": source_text},
    )
    assert response.status_code == 422, response.text
    assert await _snapshot(db_session, batch_id) == before
    assert not parser.calls


@pytest.mark.parametrize(
    "target", ["foreign-batch", "foreign-item", "standalone", "missing-batch", "missing-item"]
)
async def test_foreign_or_missing_batch_item_is_404(
    miniapp_client, db_session, seed_employee, monkeypatch, target  # noqa: F811
):
    own = await _draft(db_session, seed_employee.id)
    other = Employee(telegram_id=910200101, name="Other employee", active=True)
    db_session.add(other)
    await db_session.flush()
    foreign = await _draft(db_session, other.id)
    standalone = await make_request(db_session, employee_id=seed_employee.id)
    await db_session.commit()
    own_id, foreign_id = own.id, foreign.id
    before = [await _snapshot(db_session, key) for key in (own_id, foreign_id)]
    batch_id, item_id, version = own_id, own.requests[0].id, own.version
    if target == "foreign-batch":
        batch_id, item_id, version = foreign_id, foreign.requests[0].id, foreign.version
    elif target == "foreign-item":
        item_id = foreign.requests[0].id
    elif target == "standalone":
        item_id = standalone.id
    elif target == "missing-batch":
        batch_id = 0
    else:
        item_id = 0
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _KNOWN}
    )
    assert response.status_code == 404, response.text
    assert [await _snapshot(db_session, key) for key in (own_id, foreign_id)] == before
    assert not parser.calls


async def test_stale_version_does_not_reparse_or_overwrite_saved_edit(
    miniapp_client, db_session, seed_employee, monkeypatch  # noqa: F811
):
    batch = await _draft(db_session, seed_employee.id)
    batch_id, item_id, version = batch.id, batch.requests[0].id, batch.version
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    first = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _KNOWN}
    )
    assert first.status_code == 200, first.text
    before = await _snapshot(db_session, batch_id)
    stale = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _UNKNOWN}
    )
    assert stale.status_code == 409, stale.text
    assert await _snapshot(db_session, batch_id) == before
    assert len(parser.calls) == 1
    assert not caller_owns_transaction.get()


@pytest.mark.parametrize(
    "status",
    [value for value in RequestBatchStatus if value not in (
        RequestBatchStatus.draft, RequestBatchStatus.awaiting_confirmation,
    )],
)
async def test_confirmed_or_terminal_batch_rejects_edit_even_with_current_version(
    miniapp_client, db_session, seed_employee, monkeypatch, status  # noqa: F811
):
    batch = await _draft(db_session, seed_employee.id)
    batch.status = status
    await db_session.commit()
    batch_id, item_id, version = batch.id, batch.requests[0].id, batch.version
    before = await _snapshot(db_session, batch_id)
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _KNOWN}
    )
    assert response.status_code == 409, response.text
    assert await _snapshot(db_session, batch_id) == before
    assert not parser.calls


@pytest.mark.parametrize("state", ["closed", "cancelled", "published"])
async def test_closed_cancelled_or_published_item_is_not_reopened(
    miniapp_client, db_session, seed_employee, monkeypatch, state  # noqa: F811
):
    batch = await _draft(db_session, seed_employee.id)
    item = batch.requests[0]
    if state == "published":
        item.price_state = RequestPriceState.published
    else:
        item.status = RequestStatus(state)
    await db_session.commit()
    batch_id, item_id, version = batch.id, item.id, batch.version
    before = await _snapshot(db_session, batch_id)
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _KNOWN}
    )
    assert response.status_code == 409, response.text
    assert await _snapshot(db_session, batch_id) == before
    assert not parser.calls


@pytest.mark.parametrize("llm_confidence", [0.0, 0.99])
async def test_unrecognized_edit_clears_old_sku_and_recomputes_review_stats(
    miniapp_client, db_session, seed_employee, mock_llm, llm_confidence  # noqa: F811
):
    batch = await _draft(db_session, seed_employee.id, f"{_KNOWN}\n{_KNOWN}")
    batch_id, item_id, version = batch.id, batch.requests[0].id, batch.version
    mock_llm.normalize_result = {
        **mock_llm.normalize_result,
        "model": "iPhone 17",
        "qty": 2,
        "confidence": llm_confidence,
    }
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _UNKNOWN}
    )
    assert response.status_code == 200, response.text
    assert response.json()["stats"] == {"recognized": 2, "needs_review": 1, "duplicates": 0}
    assert response.json()["items"][0]["needs_review"] is True
    saved = await _snapshot(db_session, batch_id)
    item = saved["items"][0]
    # A schema-validated LLM suggestion still cannot invent the deterministic SKU.
    assert item["canonical_sku_key"] is None
    assert item["requested_qty"] == (2 if llm_confidence else 1)
    assert item["normalization_confidence"] == pytest.approx(llm_confidence or 0.4)
    assert saved["batch"]["items_unresolved"] == 1
    assert mock_llm.normalize_calls == 1
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0


async def test_cancel_after_edit_preserves_normalization_and_other_batch(
    miniapp_client, db_session, seed_employee, monkeypatch  # noqa: F811
):
    batch = await _draft(db_session, seed_employee.id)
    other = await _draft(db_session, seed_employee.id)
    batch_id, other_id, item_id, version = batch.id, other.id, batch.requests[0].id, batch.version
    other_before = await _snapshot(db_session, other_id)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    edited = await miniapp_client.post(
        _item_url(batch_id, item_id), json={"version": version, "source_text": _KNOWN}
    )
    assert edited.status_code == 200, edited.text
    edited_before = await _snapshot(db_session, batch_id)
    cancelled = await miniapp_client.post(
        f"/miniapp/requests/batches/{batch_id}/cancel",
        json={"version": edited.json()["batch"]["version"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["batch"]["version"] == version + 2
    after = await _snapshot(db_session, batch_id)
    assert after["batch"]["status"] == "cancelled"
    assert after["batch"]["source_text"] == edited_before["batch"]["source_text"]
    for before_item, after_item in zip(edited_before["items"], after["items"], strict=True):
        assert after_item["status"] == RequestStatus.cancelled
        for field in ("source_text", "source_line", "canonical_sku_key", "normalized_json", "requested_qty"):
            assert after_item[field] == before_item[field]
    assert await _snapshot(db_session, other_id) == other_before
    parser = spy_through(monkeypatch, batches, "parse_batch_line_record")
    rejected = await miniapp_client.post(
        _item_url(batch_id, item_id),
        json={"version": cancelled.json()["batch"]["version"], "source_text": _UNKNOWN},
    )
    assert rejected.status_code == 409
    assert await _snapshot(db_session, batch_id) == after
    assert not parser.calls
    assert await db_session.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
