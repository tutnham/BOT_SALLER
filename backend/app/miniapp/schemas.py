"""Тело запросов мини-аппа. Денежные поля — строки: pydantic v2 не приводит
число к ``str``, поэтому JSON-число в поле цены даёт 422, а не float-денег.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field


def parse_money(value: str) -> Decimal:
    try:
        parsed = Decimal(value.strip().replace(" ", "").replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("цена должна быть десятичной строкой") from exc
    if not parsed.is_finite():
        raise ValueError("цена должна быть конечным числом")
    return parsed


class SessionIn(BaseModel):
    init_data: str = Field(min_length=1, max_length=16384)


class RequestCreateIn(BaseModel):
    source_text: str = Field(min_length=1, max_length=8000)
    group_chat_id: int | None = None
    # Владелец действует не «от себя»: заявки создаются на сотрудника.
    employee_id: int | None = Field(default=None, ge=1)


class SetPriceIn(BaseModel):
    price: str = Field(min_length=1, max_length=32)
    supplier_id: int | None = None
    qty: int | None = Field(default=None, ge=1)

    def amount(self) -> Decimal:
        return parse_money(self.price)


class DealIn(BaseModel):
    supplier_id: int | None = None
    final_price: str | None = Field(default=None, max_length=32)

    def amount(self) -> Decimal | None:
        return None if self.final_price is None else parse_money(self.final_price)


class BargainIn(BaseModel):
    target_price: str = Field(min_length=1, max_length=32)
    supplier_id: int | None = None

    def amount(self) -> Decimal:
        return parse_money(self.target_price)


class RecheckIn(BaseModel):
    hours: int | None = Field(default=None, ge=1, le=24 * 14)


class BindIn(BaseModel):
    request_id: int = Field(ge=1)


class BindSupplierIn(BaseModel):
    supplier_id: int = Field(ge=1)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=4096)
    dedupe_key: str = Field(min_length=1, max_length=128)


class EmployeeIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    telegram_id: int


class SupplierIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    telegram_id: int | None = None


class MarkupIn(BaseModel):
    markup_rub: str = Field(min_length=1, max_length=32)

    def amount(self) -> Decimal:
        return parse_money(self.markup_rub)


class PublishChannelIn(BaseModel):
    chat_id: int
    title: str | None = Field(default=None, max_length=256)


class PriceChannelIn(BaseModel):
    channel: str = Field(min_length=1, max_length=256)


class CloseIn(BaseModel):
    reason: str | None = Field(default=None, max_length=256)


class ConfirmIn(BaseModel):
    confirmed: bool = False
