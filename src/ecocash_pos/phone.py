import re

from .errors import ValidationError

_LOCAL = re.compile(r"^(77|78|71|73)\d{7}$")


def normalize_msisdn(phone, fmt="local"):
    digits = re.sub(r"[\s\-()+]", "", str(phone or ""))
    if digits.startswith("263"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if not _LOCAL.match(digits):
        raise ValidationError("Invalid Zimbabwe mobile number", "msisdn")
    return "263" + digits if fmt == "international" else digits


def mask_msisdn(phone):
    phone = str(phone or "")
    return phone[:4] + "***" + phone[-2:] if len(phone) > 6 else "***"
