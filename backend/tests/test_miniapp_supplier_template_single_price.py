"""Поставщик в торге не должен увидеть чужую цену: текст только из шаблонов TEMPLATES."""

from __future__ import annotations

import string
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.templates.messages_ru import TEMPLATES
from tests.miniapp_support import (
    EMPLOYEE_TG_ID,
    login,
    make_quote,
    make_request,
    miniapp_client,  # noqa: F401
)

SUPPLIER_FACING = ("ask", "bargain", "recheck")
PLACEHOLDER_ALLOWED = {
    "ask": {"request_id", "source_text", "qty"},
    "bargain": {"request_id", "target_price"},
    "recheck": {"request_id"},
}


def _placeholders(text: str) -> set[str]:
    return {field for _, field, _, _ in string.Formatter().parse(text) if field}


def test_supplier_templates_have_no_price_of_others() -> None:
    for name in SUPPLIER_FACING:
        assert name in TEMPLATES
        found = _placeholders(TEMPLATES[name])
        assert found <= PLACEHOLDER_ALLOWED[name], (name, found)


async def test_bargain_message_carries_only_target_price(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
    mock_telegram,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(
        db_session, request_id=request.id, supplier_id=seed_suppliers[0].id
    )
    await make_quote(
        db_session,
        request_id=request.id,
        supplier_id=seed_suppliers[1].id,
        price=Decimal("90000.00"),
    )
    await login(miniapp_client, EMPLOYEE_TG_ID)
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/bargain", json={"target_price": "80000"}
    )
    assert response.status_code == 200, response.text

    supplier_chats = {int(s.telegram_id) for s in seed_suppliers if s.telegram_id}
    outbound = [text for chat_id, text, _ in mock_telegram.sent if chat_id in supplier_chats]
    assert outbound, "торг обязан что-то отправить поставщику"
    for text in outbound:
        assert "80000" in text, text
        assert "85000" not in text, text
        assert "90000" not in text, text


async def test_bargain_sends_nothing_when_rfq_is_off(
    miniapp_client: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    seed_employee,
    seed_suppliers,
    mock_telegram,
    rfq_off,
) -> None:
    request = await make_request(db_session, employee_id=seed_employee.id)
    await make_quote(db_session, request_id=request.id, supplier_id=seed_suppliers[0].id)
    await login(miniapp_client, EMPLOYEE_TG_ID)
    mock_telegram.sent.clear()
    response = await miniapp_client.post(
        f"/miniapp/requests/{request.id}/bargain", json={"target_price": "80000"}
    )
    assert response.status_code == 403
    assert mock_telegram.sent == []
