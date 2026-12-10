import itertools
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .errors import ConnectError, ReadTimeout

PIN_OUTCOMES = {
    "0000": ("SUCCESS", "Transaction Successful"),
    "1111": ("FAILED", "Insufficient Balance"),
    "2222": ("FAILED", "Transaction Failed - Invalid PIN"),
    "9999": ("FAILED", "Transaction Limit Exceeded"),
}

_EPOCH = datetime(2026, 1, 1, 8, 0, 0, tzinfo=timezone.utc)
_LOOKUP = re.compile(r"^/payment/v1/(?P<msisdn>[^/]+)/transactions/amount/(?P<correlator>[^/]+)$")
_MSISDN = re.compile(r"^(263)?(77|78|71|73)\d{7}$")


@dataclass
class SimTransaction:
    correlator: str
    msisdn: str
    amount: Decimal
    currency: str
    reference_code: str
    reference: str
    created_at: float
    pin: "str | None"
    delay: float
    kind: str = "charge"
    original_reference: str = ""
    refunded: Decimal = Decimal("0")
    final: "tuple | None" = None

    def resolve(self, now):
        if self.final:
            return self.final
        if self.pin is None or now - self.created_at < self.delay:
            return ("PENDING", "PENDING SUBSCRIBER VALIDATION")
        self.final = PIN_OUTCOMES.get(self.pin, ("FAILED", "Transaction Failed"))
        return self.final


class SimulatedEcoCash:
    def __init__(self, *, default_pin="0000", default_delay=0.0, merchant_code="001535"):
        self.default_pin = default_pin
        self.default_delay = default_delay
        self.merchant_code = merchant_code
        self.now = 0.0
        self.calls = []
        self.transactions = {}
        self._by_reference = {}
        self._scripts = {}
        self._faults = []
        self._lose_response = []
        self._counter = itertools.count(1)

    def advance(self, seconds):
        self.now += seconds

    def script(self, msisdn, pin="0000", delay=None):
        self._scripts[_local(msisdn)] = (pin, self.default_delay if delay is None else delay)

    def fail_next(self, kind, times=1, method=None):
        self._faults.extend([(kind, method)] * times)

    def lose_next_response(self, times=1):
        self._lose_response.extend([True] * times)

    def request(self, method, path, json=None):
        self.calls.append((method, path, json))
        fault = self._take_fault(method)
        if fault:
            return fault
        if method == "POST" and path == "/payment/v1/transactions/amount/":
            status, body = self._charge(json or {})
            if self._lose_response:
                self._lose_response.pop()
                raise ReadTimeout("simulated lost response")
            return status, body
        if method == "POST" and path == "/payment/v1/transactions/refund/":
            return self._refund(json or {})
        match = _LOOKUP.match(path)
        if method == "GET" and match:
            return self._lookup(match["msisdn"], match["correlator"])
        return 404, _error("E008", "Not found")

    def _take_fault(self, method):
        for i, (kind, only) in enumerate(self._faults):
            if only and only != method:
                continue
            self._faults.pop(i)
            if kind == "connect":
                raise ConnectError("simulated connect failure")
            if kind == "read_timeout":
                raise ReadTimeout("simulated read timeout")
            code = {"http_401": 401, "http_500": 500, "http_503": 503}[kind]
            return code, _error({401: "E006", 500: "E014", 503: "E015"}[code], f"Simulated {code}")
        return None

    def _charge(self, body):
        problem = _validate(body)
        if problem:
            return problem
        key = (_local(body["endUserId"]), body["clientCorrelator"])
        if key in self.transactions:
            return 400, _error("E005", "Duplicate correlator")
        info = body["paymentAmount"]["charginginformation"]
        pin, delay = self._scripts.get(key[0], (self.default_pin, self.default_delay))
        txn = SimTransaction(
            correlator=key[1],
            msisdn=key[0],
            amount=Decimal(str(info["amount"])),
            currency=info["currency"],
            reference_code=body.get("referenceCode", ""),
            reference=self._new_reference("MP", "T"),
            created_at=self.now,
            pin=pin,
            delay=delay,
        )
        self.transactions[key] = txn
        self._by_reference[txn.reference] = txn
        return 200, self._view(txn, "PENDING", "Transaction Successful")

    def _lookup(self, msisdn, correlator):
        txn = self.transactions.get((_local(msisdn), correlator))
        if not txn:
            return 404, _error("E008", "Transaction not found")
        status, message = txn.resolve(self.now)
        return 200, self._view(txn, status, message)

    def _refund(self, body):
        problem = _validate(body, refund=True)
        if problem:
            return problem
        original = self._by_reference.get(body["originalEcocashReference"])
        if not original or original.kind != "charge":
            return 404, _error("E008", "Original transaction not found")
        if original.resolve(self.now)[0] != "SUCCESS":
            return 409, _error("E009", "Transaction not eligible for refund")
        amount = Decimal(str(body["paymentAmount"]["charginginformation"]["amount"]))
        if amount + original.refunded > original.amount:
            return 422, _error("E012", "Refund amount exceeds original payment")
        key = (_local(body["endUserId"]), body["clientCorrelator"])
        if key in self.transactions:
            return 400, _error("E005", "Duplicate correlator")
        original.refunded += amount
        txn = SimTransaction(
            correlator=key[1],
            msisdn=key[0],
            amount=amount,
            currency=original.currency,
            reference_code=body.get("referenceCode", ""),
            reference=self._new_reference("RF", "R"),
            created_at=self.now,
            pin="0000",
            delay=0,
            kind="refund",
            original_reference=original.reference,
        )
        txn.final = ("SUCCESS", "Refund processed successfully")
        self.transactions[key] = txn
        self._by_reference[txn.reference] = txn
        return 200, self._view(txn, "SUCCESS", "Refund processed successfully")

    def _view(self, txn, status, message):
        body = {
            "transactionId": txn.reference,
            "clientCorrelator": txn.correlator,
            "status": status,
            "statusCode": "200",
            "statusMessage": message,
            "endUserId": txn.msisdn,
            "amount": float(txn.amount),
            "currency": txn.currency,
            "merchantCode": self.merchant_code,
            "referenceCode": txn.reference_code,
            "timestamp": (_EPOCH + timedelta(seconds=txn.created_at)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if txn.kind == "refund":
            body["originalReference"] = txn.original_reference
        return body

    def _new_reference(self, prefix, tag):
        stamp = (_EPOCH + timedelta(seconds=self.now)).strftime("%y%m%d.%H%M")
        return f"{prefix}{stamp}.{tag}{next(self._counter):07d}"


def _local(msisdn):
    digits = re.sub(r"\D", "", str(msisdn))
    return digits[3:] if digits.startswith("263") else digits.lstrip("0")


def _error(code, message):
    return {"statusCode": code, "statusMessage": message}


def _validate(body, refund=False):
    required = ["clientCorrelator", "endUserId", "paymentAmount", "merchantCode", "merchantPin"]
    if refund:
        required.append("originalEcocashReference")
    missing = [k for k in required if not body.get(k)]
    if missing:
        return 400, _error("E001", f"Missing required field: {missing[0]}")
    if not _MSISDN.match(re.sub(r"\D", "", str(body["endUserId"]))):
        return 400, _error("E002", "Invalid MSISDN format")
    info = body["paymentAmount"].get("charginginformation") or {}
    if info.get("currency") not in ("USD", "ZWG"):
        return 400, _error("E003", "Invalid currency")
    try:
        amount = Decimal(str(info.get("amount")))
        if amount <= 0 or amount != amount.quantize(Decimal("0.01")):
            raise InvalidOperation
    except InvalidOperation:
        return 400, _error("E004", "Invalid amount")
    return None
