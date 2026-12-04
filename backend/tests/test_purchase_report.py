from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Deal, DealOutcome, Request, RequestStatus, Supplier
from app.services.purchase_report_service import (
    _csv_cell,
    _resolve_range,
    build_purchase_report_csv,
    build_purchase_report_telegram,
)


@pytest.mark.asyncio
async def test_purchase_report_command_requires_role(
    db_session: AsyncSession,
) -> None:
    from app.handlers.purchase_report_commands import handle_purchase_report_command
    from tests.conftest import MockTelegramClient

    telegram = MockTelegramClient()
    consumed = await handle_purchase_report_command(
        db_session,
        text="/purchase_report today",
        chat_id=1,
        telegram_id=111,
        telegram=telegram,
    )
    assert consumed is True
    assert telegram.sent == []


def test_csv_formula_injection_prefix() -> None:
    assert _csv_cell("=cmd") == "'=cmd"
    assert _csv_cell("+1+1") == "'+1+1"
    assert _csv_cell("17 Air") == "17 Air"


@pytest.mark.asyncio
async def test_empty_purchase_report_day(db_session: AsyncSession) -> None:
    text = await build_purchase_report_telegram(
        db_session, period="day", on_day=datetime(2099, 1, 1, tzinfo=UTC).date()
    )
    assert "<b>Закупки за 01.01.2099</b>" in text
    assert "За этот день закрытых закупок нет." in text
    assert "Общий итог" not in text
    assert "0 ₽" not in text


@pytest.mark.asyncio
async def test_report_reads_deals_not_quotes(
    db_session: AsyncSession,
    seed_employee,
    seed_client_group,
    seed_suppliers: list[Supplier],
    seed_owner,
) -> None:
    request = Request(
        group_chat_id=seed_client_group.chat_id,
        employee_id=seed_employee.id,
        source_text="17 Air 256GB Black",
        status=RequestStatus.closed,
        canonical_sku_key="v1|apple|iphone|17-air|256|black|*|*",
        requested_qty=1,
    )
    db_session.add(request)
    await db_session.flush()
    db_session.add(
        Deal(
            request_id=request.id,
            chosen_supplier_id=seed_suppliers[0].id,
            final_price=Decimal("92000"),
            outcome=DealOutcome.won,
            closed_at=datetime.now(UTC),
            purchased_qty=1,
            client_unit_price=Decimal("92500"),
            recorded_by_employee_id=seed_employee.id,
        )
    )
    await db_session.flush()
    text = await build_purchase_report_telegram(db_session, period="day")
    assert "17 Air 256GB Black" in text
    assert "92 000" in text
    assert seed_suppliers[0].name in text
    assert "Маржа: 500 ₽" in text
    assert "клиенту 92 500 ₽" in text

    start = datetime.now(UTC) - timedelta(days=1)
    end = datetime.now(UTC) + timedelta(days=1)
    csv_body = await build_purchase_report_csv(db_session, start=start, end=end)
    assert "92000" in csv_body
    assert "92500" in csv_body


@pytest.mark.asyncio
async def test_purchase_report_week_period_label() -> None:
    start, end, label, hint = _resolve_range(
        period="week",
        on_day=None,
        tz_name="Europe/Moscow",
    )
    assert start < end
    assert "–" in label
    assert "последние 7 дней" in hint


@pytest.mark.asyncio
async def test_purchase_report_command_no_csv_when_empty(
    db_session: AsyncSession,
    seed_owner,
) -> None:
    from app.handlers.purchase_report_commands import handle_purchase_report_command
    from tests.conftest import MockTelegramClient

    telegram = MockTelegramClient()
    await handle_purchase_report_command(
        db_session,
        text="/purchase_report 2099-01-01",
        chat_id=int(seed_owner.telegram_id),
        telegram_id=int(seed_owner.telegram_id),
        telegram=telegram,
        attach_csv=True,
    )
    assert len(telegram.sent) == 1
    assert telegram.parse_modes[0] == "HTML"
    assert "<pre>" not in telegram.sent[0][1]


@pytest.mark.asyncio
async def test_purchase_report_button_no_csv(
    db_session: AsyncSession,
    seed_owner,
) -> None:
    from app.handlers.purchase_report_commands import send_purchase_report
    from tests.conftest import MockTelegramClient

    telegram = MockTelegramClient()
    await send_purchase_report(
        db_session,
        chat_id=int(seed_owner.telegram_id),
        telegram=telegram,
        period="day",
        attach_csv=False,
    )
    assert len(telegram.sent) == 1
    assert telegram.parse_modes[0] == "HTML"
    markup = telegram.sent[0][2]
    assert markup is not None
    keyboard = markup.get("inline_keyboard") or []
    labels = [btn.get("text") for row in keyboard for btn in row]
    assert "Сегодня" in labels
    assert "7 дней" in labels


def test_truncation_preserves_all_purchase_and_margin_totals(monkeypatch):
    from app.services import purchase_report_service as reports
    from app.templates.messages_ru import render_template
    from app.templates.report_fallback import _format_money

    supplier_a = Supplier(name="A", active=True)
    supplier_b = Supplier(name="B", active=True)
    deals = []
    for index in range(5):
        deals.append(
            Deal(
                request=Request(
                    source_text="visible" if index == 0 else "long product " * 100
                ),
                chosen_supplier=supplier_a if index < 3 else supplier_b,
                final_price=Decimal("100.25"),
                client_unit_price=Decimal("105.50"),
                purchased_qty=2,
            )
        )
    # One visible row; hidden rows include a completely hidden supplier.
    monkeypatch.setattr(reports, "_PURCHASE_REPORT_MAX_LEN", 500)
    text = reports._render_purchase_report_html(
        deals, period_label="today", empty_hint="none"
    )
    assert "visible" in text
    assert render_template("purchase_report_truncated", count=4) in text
    assert (
        render_template(
            "purchase_report_grand_total", total=_format_money(Decimal("1002.50"))
        )
        in text
    )
    assert (
        render_template(
            "purchase_report_margin_total", margin=_format_money(Decimal("52.50"))
        )
        in text
    )
    assert len(text) <= 500


def test_report_all_rows_hidden_still_has_total(monkeypatch):
    from app.services import purchase_report_service as reports
    from app.templates.messages_ru import render_template
    from app.templates.report_fallback import _format_money

    deal = Deal(
        request=Request(source_text="product " * 1000),
        chosen_supplier=Supplier(name="supplier", active=True),
        final_price=Decimal("10.25"),
        purchased_qty=3,
        client_unit_price=None,
    )
    monkeypatch.setattr(reports, "_PURCHASE_REPORT_MAX_LEN", 500)
    text = reports._render_purchase_report_html(
        [deal], period_label="today", empty_hint="none"
    )
    assert render_template("purchase_report_truncated", count=1) in text
    assert (
        render_template(
            "purchase_report_grand_total", total=_format_money(Decimal("30.75"))
        )
        in text
    )
    assert "Маржа:" not in text
    assert len(text) <= 500
