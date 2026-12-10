import time

from . import outcome
from .config import MerchantConfig
from .errors import (
    APIError,
    AuthError,
    CircuitOpen,
    ConnectError,
    DuplicateCorrelator,
    NotFound,
    ReadTimeout,
    ValidationError,
)
from .models import ChargeRequest, RefundRequest
from .money import normalize_currency, to_money, wire_amount
from .outcome import Result, Status
from .phone import normalize_msisdn
from .resilience import RetryPolicy, breaker_for, run_with_retry
from .transport import RequestsTransport

CHARGE_PATH = "/payment/v1/transactions/amount/"
REFUND_PATH = "/payment/v1/transactions/refund/"
LOOKUP_PATH = "/payment/v1/{msisdn}/transactions/amount/{correlator}"

BUSINESS_STATUSES = (409, 422)


class EcoCashClient:
    def __init__(self, config: MerchantConfig, transport=None, *, retry=None, breaker=None, sleep=time.sleep, clock=time.monotonic):
        self.config = config
        self.transport = transport or RequestsTransport(config)
        self.retry = retry or RetryPolicy()
        self.breaker = breaker or breaker_for(f"{config.environment}:{config.merchant_code}")
        self._sleep = sleep
        self._clock = clock

    def charge(self, request: ChargeRequest) -> Result:
        msisdn = normalize_msisdn(request.msisdn, self.config.msisdn_format)
        amount = to_money(request.amount)
        currency = normalize_currency(request.currency or self.config.currency)
        payload = {
            "clientCorrelator": request.correlator,
            "referenceCode": request.reference_code,
            "tranType": "MER",
            "endUserId": msisdn,
            "paymentAmount": {
                "charginginformation": {
                    "amount": wire_amount(amount, self.config.amount_format),
                    "currency": currency,
                    "description": request.description,
                },
                "chargeMetaData": {
                    "channel": request.channel or self.config.channel,
                    "purchaseCategoryCode": "Online Payment",
                    "onBeHalfOf": self.config.super_merchant_name,
                },
            },
            **self.config.merchant_fields(),
        }
        if request.notify_url:
            payload["notifyUrl"] = request.notify_url
        try:
            body = self._post(CHARGE_PATH, payload, retry_server_errors=True)
        except ReadTimeout:
            return self._uncertain("charge", request.correlator, msisdn, amount, currency)
        except DuplicateCorrelator:
            return self.lookup(msisdn, request.correlator)
        except APIError as exc:
            if exc.status_code in BUSINESS_STATUSES:
                return self._declined("charge", request.correlator, msisdn, exc)
            if (exc.status_code or 0) >= 500:
                return self._uncertain("charge", request.correlator, msisdn, amount, currency)
            raise
        result = outcome.parse(body, kind="charge", correlator=request.correlator, msisdn=msisdn)
        return _with_defaults(result, amount, currency)

    def lookup(self, msisdn, correlator) -> Result:
        msisdn = normalize_msisdn(msisdn, self.config.msisdn_format)
        path = LOOKUP_PATH.format(msisdn=msisdn, correlator=correlator)
        body = self._get(path)
        return outcome.parse(body, kind="charge", correlator=correlator, msisdn=msisdn)

    def refund(self, request: RefundRequest) -> Result:
        msisdn = normalize_msisdn(request.msisdn, self.config.msisdn_format)
        amount = to_money(request.amount)
        currency = normalize_currency(request.currency or self.config.currency)
        if not request.original_reference:
            raise ValidationError("original_reference is required", "original_reference")
        tran_type = request.tran_type or self.config.refund_tran_type
        payload = {
            "clientCorrelator": request.correlator,
            "referenceCode": request.reference_code,
            "tranType": tran_type,
            "originalEcocashReference": request.original_reference,
            "endUserId": msisdn,
            "paymentAmount": {
                "charginginformation": {
                    "amount": wire_amount(amount, self.config.amount_format),
                    "currency": currency,
                    "description": request.description,
                },
                "chargeMetaData": {"channel": self.config.channel},
            },
            **self.config.merchant_fields(),
        }
        if request.notify_url:
            payload["notifyUrl"] = request.notify_url
        try:
            body = self._post(REFUND_PATH, payload, retry_server_errors=False)
        except (ReadTimeout, DuplicateCorrelator):
            return self._uncertain("refund", request.correlator, msisdn, amount, currency, request.original_reference)
        except APIError as exc:
            if exc.status_code in BUSINESS_STATUSES or exc.status_code == 404:
                return self._declined("refund", request.correlator, msisdn, exc, request.original_reference)
            if (exc.status_code or 0) >= 500:
                return self._uncertain("refund", request.correlator, msisdn, amount, currency, request.original_reference)
            raise
        result = outcome.parse(body, kind="refund", correlator=request.correlator, msisdn=msisdn)
        return _with_defaults(result, amount, currency, request.original_reference)

    def wait(self, msisdn, correlator, *, timeout=120.0, interval=3.0, max_interval=15.0, backoff=1.5) -> Result:
        deadline = self._clock() + timeout
        delay = interval
        last = Result(kind="charge", correlator=correlator, status=Status.PENDING, msisdn=str(msisdn))
        while True:
            try:
                last = self.lookup(msisdn, correlator)
                if last.is_final:
                    return last
            except (NotFound, ReadTimeout, ConnectError):
                pass
            except APIError as exc:
                if exc.status_code is None or exc.status_code < 500:
                    raise
            if self._clock() >= deadline:
                return last
            self._sleep(delay)
            delay = min(delay * backoff, max_interval)

    def close(self):
        close = getattr(self.transport, "close", None)
        if close:
            close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _post(self, path, payload, *, retry_server_errors):
        def retryable(exc):
            if isinstance(exc, (CircuitOpen, AuthError, DuplicateCorrelator)):
                return False
            if isinstance(exc, ConnectError):
                return True
            if isinstance(exc, APIError):
                allowed = (429, 502, 503, 504) + ((500,) if retry_server_errors else ())
                return exc.status_code in allowed
            return False

        return self._call("POST", path, payload, retryable)

    def _get(self, path):
        def retryable(exc):
            if isinstance(exc, (ConnectError, ReadTimeout)):
                return True
            return isinstance(exc, APIError) and exc.status_code in (429, 500, 502, 503, 504)

        return self._call("GET", path, None, retryable)

    def _call(self, method, path, payload, retryable):
        def attempt():
            return self.breaker.call(lambda: self._send(method, path, payload))

        return run_with_retry(attempt, self.retry, retryable, sleep=self._sleep)

    def _send(self, method, path, payload):
        status, body = self.transport.request(method, path, payload)
        if 200 <= status < 300:
            return body
        code = str(body.get("statusCode") or body.get("responseCode") or "")
        message = str(body.get("statusMessage") or body.get("message") or body.get("error") or "EcoCash error")
        if status in (401, 403):
            raise AuthError(message, status, code, body)
        if status == 404:
            raise NotFound(message, status, code, body)
        if code == "E005" or "duplicate" in message.lower():
            raise DuplicateCorrelator(message, status, code, body)
        raise APIError(message, status, code, body)

    @staticmethod
    def _uncertain(kind, correlator, msisdn, amount, currency, original=""):
        return Result(
            kind=kind,
            correlator=correlator,
            status=Status.PENDING,
            message="No answer from EcoCash yet",
            amount=amount,
            currency=currency,
            msisdn=msisdn,
            original_reference=original,
            uncertain=True,
        )

    @staticmethod
    def _declined(kind, correlator, msisdn, exc, original=""):
        body = exc.body
        result = outcome.parse(
            {**body, "responseCode": body.get("responseCode") or exc.code or "422"},
            kind=kind,
            correlator=correlator,
            msisdn=msisdn,
        )
        return result if not original else _replace(result, original_reference=original)


def _replace(result, **changes):
    from dataclasses import replace

    return replace(result, **changes)


def _with_defaults(result, amount, currency, original=""):
    changes = {}
    if result.amount is None:
        changes["amount"] = amount
    if not result.currency:
        changes["currency"] = currency
    if original and not result.original_reference:
        changes["original_reference"] = original
    return _replace(result, **changes) if changes else result
