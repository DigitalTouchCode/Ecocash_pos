from decimal import Decimal, InvalidOperation

from .errors import ValidationError

CENT = Decimal("0.01")
CURRENCIES = ("USD", "ZWG")


def to_money(value, field="amount"):
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValidationError("Amount is not a number", field) from None
    if not amount.is_finite() or amount <= 0:
        raise ValidationError("Amount must be positive", field)
    if amount != amount.quantize(CENT):
        raise ValidationError("Amount has more than 2 decimal places", field)
    return amount.quantize(CENT)


def normalize_currency(code):
    code = str(code or "").strip().upper()
    if code == "ZIG":
        code = "ZWG"
    if code not in CURRENCIES:
        raise ValidationError("Currency must be USD or ZWG", "currency")
    return code


def wire_amount(amount, fmt="number"):
    return f"{amount:.2f}" if fmt == "string" else float(amount)
