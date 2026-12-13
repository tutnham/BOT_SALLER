from decimal import Decimal


def format_rub(amount: Decimal) -> str:
    quantized = amount.quantize(Decimal("0.01"))
    if quantized == quantized.to_integral():
        text = f"{int(quantized):,}".replace(",", " ")
    else:
        text = f"{quantized:,.2f}".replace(",", " ")
    return f"{text} ₽"
