import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum


class Status(str, Enum):
    PENDING = "PENDING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class Decline(str, Enum):
    INSUFFICIENT_FUNDS = "insufficient_funds"
    WRONG_PIN = "wrong_pin"
    LIMIT_EXCEEDED = "limit_exceeded"
    BARRED = "barred"
    CANCELLED = "cancelled"
    NOT_ELIGIBLE = "not_eligible"
    OTHER = "other"


CASHIER_MESSAGES = {
    Decline.INSUFFICIENT_FUNDS: "The customer does not have enough EcoCash balance.",
    Decline.WRONG_PIN: "The customer entered the wrong PIN. Ask them to try again.",
    Decline.LIMIT_EXCEEDED: "The customer has reached their EcoCash transaction limit.",
    Decline.BARRED: "This EcoCash number cannot transact.",
    Decline.CANCELLED: "The customer cancelled the payment.",
    Decline.NOT_ELIGIBLE: "This payment cannot be refunded.",
    Decline.OTHER: "EcoCash declined the payment.",
}

_SUCCESS = {"SUCCESS", "SUCCESSFUL", "COMPLETED", "CHARGED", "REFUNDED", "REVERSED"}
_FAILED = {"FAILED", "DECLINED", "REJECTED", "CANCELLED", "CANCELED", "USERCANCELLED", "EXPIRED"}
_PENDING_WORDS = ("PENDING", "PROCESSING", "INITIATED", "SUBMITTED")
_ERROR_CODE = re.compile(r"^E\d{3}$")

_BY_CODE = {
    "E010": Decline.INSUFFICIENT_FUNDS,
    "E011": Decline.BARRED,
    "E013": Decline.LIMIT_EXCEEDED,
    "E009": Decline.NOT_ELIGIBLE,
    "E012": Decline.NOT_ELIGIBLE,
}
_BY_TEXT = (
    ("insufficient", Decline.INSUFFICIENT_FUNDS),
    ("invalid pin", Decline.WRONG_PIN),
    ("incorrect pin", Decline.WRONG_PIN),
    ("wrong pin", Decline.WRONG_PIN),
    ("limit", Decline.LIMIT_EXCEEDED),
    ("barred", Decline.BARRED),
    ("cancel", Decline.CANCELLED),
    ("not eligible", Decline.NOT_ELIGIBLE),
    ("already refunded", Decline.NOT_ELIGIBLE),
    ("exceeds", Decline.NOT_ELIGIBLE),
)


@dataclass(frozen=True)
class Result:
    kind: str
    correlator: str
    status: Status
    reference: str = ""
    code: str = ""
    message: str = ""
    decline: "Decline | None" = None
    amount: "Decimal | None" = None
    currency: str = ""
    msisdn: str = ""
    original_reference: str = ""
    uncertain: bool = False
    raw: dict = field(default_factory=dict)

    @property
    def is_final(self):
        return self.status is not Status.PENDING

    @property
    def ok(self):
        return self.status is Status.SUCCESS

    @property
    def cashier_message(self):
        return CASHIER_MESSAGES[self.decline] if self.decline else ""


def classify_decline(code, message):
    if code in _BY_CODE:
        return _BY_CODE[code]
    text = (message or "").lower()
    for needle, decline in _BY_TEXT:
        if needle in text:
            return decline
    return Decline.OTHER


def _status(body):
    response_code = str(body.get("responseCode") or "").strip()
    if response_code:
        return Status.SUCCESS if response_code == "00" else Status.FAILED
    status_code = str(body.get("statusCode") or "").strip()
    for key in ("status", "transactionOperationStatus", "transactionStatus"):
        word = str(body.get(key) or "").strip().upper()
        if not word:
            continue
        if word in _SUCCESS:
            return Status.SUCCESS
        if word in _FAILED:
            return Status.FAILED
        if any(p in word for p in _PENDING_WORDS):
            return Status.PENDING
    if status_code == "00":
        return Status.SUCCESS
    if _ERROR_CODE.match(status_code):
        return Status.FAILED
    return Status.PENDING


def _decimal(value):
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except InvalidOperation:
        return None


def parse(body, *, kind, correlator, msisdn=""):
    body = body or {}
    status = _status(body)
    code = str(body.get("responseCode") or body.get("statusCode") or "").strip()
    if code == "200":
        code = ""
    message = str(body.get("statusMessage") or body.get("responseMessage") or "").strip()
    reference = str(
        body.get("ecocashReference") or body.get("transactionId") or body.get("serverReferenceCode") or ""
    ).strip()
    decline = classify_decline(code, message) if status is Status.FAILED else None
    return Result(
        kind=kind,
        correlator=str(body.get("clientCorrelator") or correlator),
        status=status,
        reference=reference,
        code=code,
        message=message,
        decline=decline,
        amount=_decimal(body.get("amount")),
        currency=str(body.get("currency") or ""),
        msisdn=str(body.get("endUserId") or msisdn),
        original_reference=str(body.get("originalReference") or body.get("originalEcocashReference") or ""),
        raw=body,
    )
