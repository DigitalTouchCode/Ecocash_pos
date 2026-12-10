import uuid
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from ecocash_pos.client import EcoCashClient
from ecocash_pos.errors import (
    APIError,
    AuthError,
    CircuitOpen,
    ConnectError,
    NotFound,
    ReadTimeout,
)
from ecocash_pos.models import ChargeRequest, RefundRequest
from ecocash_pos.money import normalize_currency, to_money
from ecocash_pos.outcome import Status
from ecocash_pos.phone import normalize_msisdn
from ecocash_pos.refunds import check_refund
from ecocash_pos.resilience import RetryPolicy

from . import conf, signals
from .models import Transaction


def build_client(merchant):
    config = merchant.config()
    transport = conf.get("TRANSPORT")
    if callable(transport) and not hasattr(transport, "request"):
        transport = transport(config)
    kwargs = dict(conf.client_kwargs())
    kwargs.setdefault("retry", RetryPolicy(attempts=conf.get("RETRY_ATTEMPTS")))
    return EcoCashClient(config, transport=transport, **kwargs)


class PaymentService:
    def __init__(self, merchant, client=None):
        self.merchant = merchant
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = build_client(self.merchant)
        return self._client

    def charge(self, msisdn, amount, *, currency=None, scope="", sale_ref="", user=None, request_id=None, description="POS Payment", meta=None):
        config = self.merchant.config()
        msisdn = normalize_msisdn(msisdn, config.msisdn_format)
        amount = to_money(amount)
        currency = normalize_currency(currency or self.merchant.currency)
        correlator = str(request_id) if request_id else str(uuid.uuid4())
        existing = Transaction.objects.filter(merchant=self.merchant, correlator=correlator).first()
        if existing:
            existing.duplicate = True
            return existing
        request = ChargeRequest(msisdn, amount, description=description, currency=currency, correlator=correlator)
        try:
            txn = Transaction.objects.create(
                merchant=self.merchant, kind=Transaction.CHARGE, msisdn=msisdn, amount=amount, currency=currency,
                description=description, correlator=correlator, reference_code=request.reference_code,
                scope=scope or self.merchant.scope, sale_ref=sale_ref, initiated_by=user, meta=meta or {},
            )
        except IntegrityError:
            existing = Transaction.objects.get(merchant=self.merchant, correlator=correlator)
            existing.duplicate = True
            return existing
        try:
            result = self.client.charge(request)
        except AuthError:
            return self._fail(txn, "Credentials rejected by EcoCash. Check the merchant settings.", source="charge")
        except CircuitOpen as exc:
            return self._fail(txn, str(exc), source="charge")
        except APIError as exc:
            return self._fail(txn, str(exc), source="charge")
        except (ConnectError, ReadTimeout):
            txn.needs_review = True
            txn.save(update_fields=["needs_review", "updated_at"])
            return txn
        return self._apply(txn, result, source="charge")

    def refresh(self, txn):
        if not txn.is_charge:
            return txn
        now = timezone.now()
        age = now - txn.created_at
        late_window = timedelta(seconds=conf.get("LATE_RECHECK_WINDOW"))
        eligible = txn.status == Transaction.PENDING or (txn.status == Transaction.TIMED_OUT and age <= late_window)
        if not eligible:
            return txn
        try:
            result = self.client.lookup(txn.msisdn, txn.correlator)
        except (NotFound, ConnectError, ReadTimeout):
            result = None
        except (AuthError, APIError):
            result = None
        if result is not None:
            txn = self._apply(txn, result, source="lookup")
        else:
            # Serialize polling workers so counters/timestamps are not lost.
            with transaction.atomic():
                locked = Transaction.objects.select_for_update().get(pk=txn.pk)
                locked.last_checked_at = now
                locked.check_count += 1
                locked.save(update_fields=["last_checked_at", "check_count", "updated_at"])
                txn.last_checked_at = locked.last_checked_at
                txn.check_count = locked.check_count
        if txn.status == Transaction.PENDING and age > timedelta(seconds=conf.get("PENDING_EXPIRY")):
            txn.transition(Transaction.TIMED_OUT, source="expiry")
        return txn

    def refund(self, original, amount, *, reason="Customer refund", approved_by=None, user=None, tran_type=None, request_id=None):
        amount = to_money(amount)
        correlator = str(request_id) if request_id else str(uuid.uuid4())
        existing = Transaction.objects.filter(merchant=self.merchant, correlator=correlator).first()
        if existing:
            existing.duplicate = True
            return existing
        tran_type = tran_type or "REF"
        try:
            with transaction.atomic():
                locked = Transaction.objects.select_for_update().get(pk=original.pk)
                if not locked.is_charge or locked.status != Transaction.SUCCESS or not locked.ecocash_reference:
                    from ecocash_pos.errors import RefundNotAllowed

                    raise RefundNotAllowed("Only a confirmed EcoCash payment can be refunded")
                check_refund(locked.amount, locked.committed_refunds(), amount)
                request = RefundRequest(locked.ecocash_reference, locked.msisdn, amount, description=reason, currency=locked.currency, correlator=correlator, tran_type=tran_type)
                txn = Transaction.objects.create(
                    merchant=self.merchant, kind=Transaction.REFUND if tran_type == "REF" else Transaction.REVERSAL,
                    msisdn=locked.msisdn, amount=amount, currency=locked.currency, description=reason, reason=reason,
                    correlator=correlator, reference_code=request.reference_code, original=locked, scope=locked.scope,
                    sale_ref=locked.sale_ref, initiated_by=user, approved_by=approved_by,
                )
        except IntegrityError:
            # A concurrent request may have won the unique correlator race.
            existing = Transaction.objects.filter(merchant=self.merchant, correlator=correlator).first()
            if existing:
                existing.duplicate = True
                return existing
            raise
        try:
            result = self.client.refund(request)
        except AuthError:
            return self._fail(txn, "Credentials rejected by EcoCash. Check the merchant settings.", source="refund")
        except (CircuitOpen, APIError) as exc:
            return self._fail(txn, str(exc), source="refund")
        except (ConnectError, ReadTimeout):
            txn.needs_review = True
            txn.save(update_fields=["needs_review", "updated_at"])
            return txn
        return self._apply(txn, result, source="refund")

    def resolve_manually(self, txn, *, success, user=None, note="", reference=""):
        # Lock the row and re-check its state before accepting an operator decision.
        with transaction.atomic():
            locked = Transaction.objects.select_for_update().get(pk=txn.pk)
            if not locked.needs_review:
                raise ValueError("This transaction is not awaiting manual review")
            if locked.status not in (Transaction.PENDING, Transaction.TIMED_OUT):
                raise ValueError("Only unresolved transactions can be manually resolved")
            previous = locked.status
            locked.needs_review = False
            locked.approved_by = locked.approved_by or user
            locked.save(update_fields=["needs_review", "approved_by", "updated_at"])
            status = Transaction.SUCCESS if success else Transaction.FAILED
            changed = locked.transition(
                status, source="manual", reference=reference,
                error=note if not success else "", payload={"note": note},
            )
            txn.refresh_from_db()
        if changed:
            self._announce(txn, previous)
        return txn

    def _fail(self, txn, message, *, source):
        previous = txn.status
        if txn.transition(Transaction.FAILED, source=source, error=message):
            self._announce(txn, previous)
        return txn

    def _apply(self, txn, result, *, source):
        previous = txn.status
        if result.status is Status.SUCCESS:
            changed = txn.transition(Transaction.SUCCESS, source=source, reference=result.reference, payload=result.raw)
        elif result.status is Status.FAILED:
            decline = result.decline.value if result.decline else ""
            changed = txn.transition(Transaction.FAILED, source=source, reference=result.reference, decline=decline, error=result.message or "Declined", payload=result.raw)
        else:
            changed = False
            txn.transition(Transaction.PENDING, source=source, payload=result.raw)
            if result.uncertain and not txn.needs_review:
                txn.needs_review = True
                txn.save(update_fields=["needs_review", "updated_at"])
        if changed:
            self._announce(txn, previous)
        return txn

    @staticmethod
    def _announce(txn, previous):
        late = previous == Transaction.TIMED_OUT
        if txn.is_charge:
            signal = signals.charge_succeeded if txn.status == Transaction.SUCCESS else signals.charge_failed
        else:
            signal = signals.refund_completed if txn.status == Transaction.SUCCESS else signals.refund_failed
        transaction.on_commit(lambda: signal.send(sender=Transaction, transaction=txn, late=late))


def sweep(merchant=None):
    stats = {"checked": 0, "success": 0, "failed": 0, "timed_out": 0, "pending": 0}
    window = timezone.now() - timedelta(seconds=conf.get("LATE_RECHECK_WINDOW"))
    qs = Transaction.objects.filter(kind=Transaction.CHARGE).select_related("merchant")
    qs = qs.filter(status=Transaction.PENDING) | qs.filter(status=Transaction.TIMED_OUT, created_at__gte=window)
    if merchant:
        qs = qs.filter(merchant=merchant)
    services = {}
    for txn in qs.iterator():
        service = services.setdefault(txn.merchant_id, PaymentService(txn.merchant))
        txn = service.refresh(txn)
        stats["checked"] += 1
        stats[txn.status] += 1
    return stats
