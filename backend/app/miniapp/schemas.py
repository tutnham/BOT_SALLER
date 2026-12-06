"""Тело запросов мини-аппа. Денежные поля — строки: pydantic v2 не приводит
число к ``str``, поэтому JSON-число в поле цены даёт 422, а не float-денег.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field, field_validator


def parse_money(value: str, *, allow_zero: bool = False) -> Decimal:
    try:
        parsed = Decimal(value.strip().replace(" ", "").replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("цена должна быть десятичной строкой") from exc
    if not parsed.is_finite():
        raise ValueError("цена должна быть конечным числом")
    if parsed < 0 or (parsed == 0 and not allow_zero):
        raise ValueError(
            "наценка должна быть >= 0" if allow_zero else "цена должна быть > 0"
        )
    if parsed > Decimal("9999999999.99"):
        raise ValueError("сумма превышает диапазон Numeric(12,2)")
    if parsed != parsed.quantize(Decimal("0.01")):
        raise ValueError("допустимо не более двух знаков после запятой")
    return parsed.quantize(Decimal("0.01"))


def _price_string(value: str | None) -> str | None:
    return None if value is None else format(parse_money(value), ".2f")


class SessionIn(BaseModel):
    init_data: str = Field(min_length=1, max_length=16384)


class RequestCreateIn(BaseModel):
    source_text: str = Field(min_length=1, max_length=8000)
    group_chat_id: int | None = None
    # Владелец действует не «от себя»: заявки создаются на сотрудника.
    employee_id: int | None = Field(default=None, ge=1)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("source_text", "idempotency_key")
    @classmethod
    def not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("поле не может быть пустым")
        return value


class BatchVersionIn(BaseModel):
    version: int = Field(ge=1)


class BatchItemIn(BatchVersionIn):
    source_text: str = Field(min_length=1, max_length=8000)

    @field_validator("source_text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("поле не может быть пустым")
        return value


class SetPriceIn(BaseModel):
    price: str = Field(min_length=1, max_length=32)
    supplier_id: int | None = None
    qty: int | None = Field(default=None, ge=1)

    _validate_price = field_validator("price")(_price_string)

    def amount(self) -> Decimal:
        return Decimal(self.price)


class DealIn(BaseModel):
    supplier_id: int | None = None
    final_price: str | None = Field(default=None, max_length=32)
    purchased_qty: int | None = Field(default=None, gt=0, le=2147483647)
    client_unit_price: str | None = Field(default=None, max_length=32)
    override_reason: str | None = Field(default=None, max_length=2000)

    _validate_prices = field_validator("final_price", "client_unit_price")(
        _price_string
    )

    def amount(self) -> Decimal | None:
        return None if self.final_price is None else Decimal(self.final_price)

    def client_amount(self) -> Decimal | None:
        return (
            None if self.client_unit_price is None else Decimal(self.client_unit_price)
        )


class BargainIn(BaseModel):
    target_price: str = Field(min_length=1, max_length=32)
    supplier_id: int | None = None

    _validate_price = field_validator("target_price")(_price_string)

    def amount(self) -> Decimal:
        return Decimal(self.target_price)


class RecheckIn(BaseModel):
    hours: int | None = Field(default=None, ge=1, le=24 * 14)


class BindIn(BaseModel):
    request_id: int = Field(ge=1)


class BindSupplierIn(BaseModel):
    supplier_id: int = Field(ge=1)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=4096)
    dedupe_key: str = Field(min_length=1, max_length=128)


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    dedupe_key: str = Field(min_length=1, max_length=128)

    @field_validator("text", "dedupe_key")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("поле не может быть пустым")
        return value


class ChatStateIn(BaseModel):
    closed: bool


class EmployeeIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    telegram_id: int


class SupplierIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    telegram_id: int | None = None


class MarkupIn(BaseModel):
    markup_rub: str = Field(min_length=1, max_length=32)

    @field_validator("markup_rub")
    @classmethod
    def validate_markup(cls, value: str) -> str:
        return format(parse_money(value, allow_zero=True), ".2f")

    def amount(self) -> Decimal:
        return Decimal(self.markup_rub)


class PublishChannelIn(BaseModel):
    chat_id: int
    title: str | None = Field(default=None, max_length=256)


class PriceChannelIn(BaseModel):
    channel: str = Field(min_length=1, max_length=256)


class CloseIn(BaseModel):
    reason: str | None = Field(default=None, max_length=256)


class ConfirmIn(BaseModel):
    confirmed: bool = False
