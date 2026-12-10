import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.utils import timezone

from ecocash_pos.config import MerchantConfig
from ecocash_pos.outcome import CASHIER_MESSAGES, Decline

from .fields import SecretField


class Merchant(models.Model):
    ENVIRONMENTS = [("sandbox", "Sandbox"), ("live", "Live")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    scope = models.CharField(max_length=100, blank=True, db_index=True)
    is_active = models.BooleanField(default=True)
    environment = models.CharField(max_length=10, choices=ENVIRONMENTS, default="sandbox")
    base_url = models.CharField(max_length=255, blank=True)
    username = models.CharField(max_length=200)
    password = SecretField()
    merchant_code = models.CharField(max_length=100)
    merchant_pin = SecretField()
    merchant_number = models.CharField(max_length=50)
    terminal_id = models.CharField(max_length=100, default="POS001")
    merchant_name = models.CharField(max_length=255)
    super_merchant_name = models.CharField(max_length=255, default="ECOCASH")
    location = models.CharField(max_length=255, default="Harare")
    currency = models.CharField(max_length=3, default="USD")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.merchant_code})"

    def config(self):
        return MerchantConfig(
            username=self.username,
            password=self.password,
            merchant_code=self.merchant_code,
            merchant_pin=self.merchant_pin,
            merchant_number=self.merchant_number,
            terminal_id=self.terminal_id,
            merchant_name=self.merchant_name,
            super_merchant_name=self.super_merchant_name,
            location=self.location,
            environment=self.environment,
            currency=self.currency,
            base_url=self.base_url,
        )


class Transaction(models.Model):
    CHARGE, REFUND, REVERSAL = "charge", "refund", "reversal"
    KINDS = [(CHARGE, "Charge"), (REFUND, "Refund"), (REVERSAL, "Reversal")]
    PENDING, SUCCESS, FAILED, TIMED_OUT = "pending", "success", "failed", "timed_out"
    STATUSES = [(PENDING, "Pending"), (SUCCESS, "Success"), (FAILED, "Failed"), (TIMED_OUT, "Timed out")]
    ALLOWED = {
        PENDING: {SUCCESS, FAILED, TIMED_OUT},
        TIMED_OUT: {SUCCESS, FAILED},
        SUCCESS: set(),
        FAILED: set(),
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    merchant = models.ForeignKey(Merchant, on_delete=models.PROTECT, related_name="transactions")
    kind = models.CharField(max_length=10, choices=KINDS, default=CHARGE)
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING)
    msisdn = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    description = models.CharField(max_length=255, blank=True)
    correlator = models.CharField(max_length=100)
    reference_code = models.CharField(max_length=100, blank=True)
    ecocash_reference = models.CharField(max_length=100, blank=True, db_index=True)
    original = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="refunds")
    scope = models.CharField(max_length=100, blank=True, db_index=True)
    sale_ref = models.CharField(max_length=100, blank=True, db_index=True)
    decline = models.CharField(max_length=30, blank=True)
    error_message = models.CharField(max_length=500, blank=True)
    needs_review = models.BooleanField(default=False)
    raw_response = models.JSONField(default=dict, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=255, blank=True)
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    check_count = models.PositiveIntegerField(default=0)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["merchant", "correlator"], name="ecocash_unique_correlator")]
        indexes = [
            models.Index(fields=["merchant", "status", "-created_at"]),
            models.Index(fields=["scope", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.kind} {self.amount} {self.currency} {self.status}"

    @property
    def is_charge(self):
        return self.kind == self.CHARGE

    @property
    def is_final(self):
        return self.status in (self.SUCCESS, self.FAILED)

    @property
    def cashier_message(self):
        if self.status == self.SUCCESS:
            return "Payment received."
        if self.status in (self.PENDING, self.TIMED_OUT):
            return "Waiting for the customer to approve on their phone."
        try:
            return CASHIER_MESSAGES[Decline(self.decline)]
        except ValueError:
            return self.error_message or CASHIER_MESSAGES[Decline.OTHER]

    def committed_refunds(self):
        total = self.refunds.filter(status__in=[self.SUCCESS, self.PENDING]).aggregate(s=Sum("amount"))["s"]
        return total or Decimal("0")

    @property
    def refundable(self):
        if not self.is_charge or self.status != self.SUCCESS:
            return Decimal("0")
        return max(self.amount - self.committed_refunds(), Decimal("0"))

    def transition(self, new_status, *, source, reference="", decline="", error="", payload=None):
        """Apply a state transition under a row lock and append its audit event atomically.

        Refreshing the row inside the lock prevents stale workers (for example a
        callback lookup racing a scheduled sweep) from overwriting a newer state.
        """
        from django.db import transaction

        if not self.pk:
            raise ValueError("A transaction must be saved before it can transition")

        with transaction.atomic():
            locked = type(self).objects.select_for_update().get(pk=self.pk)
            old = locked.status
            if new_status != old and new_status not in self.ALLOWED.get(old, set()):
                # Keep this instance synchronized with the authoritative row.
                self.refresh_from_db()
                return False

            now = timezone.now()
            fields = ["last_checked_at", "check_count", "updated_at"]
            locked.last_checked_at = now
            locked.check_count += 1
            if payload is not None:
                locked.raw_response = payload
                fields.append("raw_response")
            changed = new_status != old
            if changed:
                locked.status = new_status
                fields.append("status")
                if new_status in (self.SUCCESS, self.FAILED):
                    locked.resolved_at = now
                    fields.append("resolved_at")
            if reference and reference != locked.ecocash_reference:
                locked.ecocash_reference = reference
                fields.append("ecocash_reference")
            if decline:
                locked.decline = decline
                fields.append("decline")
            if error:
                locked.error_message = error[:500]
                fields.append("error_message")
            locked.save(update_fields=fields)

            if changed:
                TransactionEvent.objects.create(
                    transaction=locked, from_status=old, to_status=new_status,
                    source=source, payload=payload or {},
                )

            # Reflect the committed-in-this-transaction state on the caller's object.
            for field in fields:
                setattr(self, field, getattr(locked, field))
            self.status = locked.status
            self.resolved_at = locked.resolved_at
        return changed



class TransactionEvent(models.Model):
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="events")
    from_status = models.CharField(max_length=10)
    to_status = models.CharField(max_length=10)
    source = models.CharField(max_length=20)
    payload = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]


class CallbackReceipt(models.Model):
    merchant = models.ForeignKey(Merchant, on_delete=models.CASCADE, related_name="callbacks")
    transaction = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="callbacks")
    body = models.JSONField(default=dict, blank=True)
    remote_addr = models.CharField(max_length=64, blank=True)
    verified = models.BooleanField(default=False)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]
