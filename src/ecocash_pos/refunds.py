from decimal import Decimal

from .errors import RefundNotAllowed


def refundable(original_amount, committed):
    return max(Decimal(original_amount) - Decimal(committed), Decimal("0"))


def check_refund(original_amount, committed, amount):
    left = refundable(original_amount, committed)
    if amount > left:
        raise RefundNotAllowed(f"Refund of {amount} exceeds the {left} still refundable")
    return left - amount
