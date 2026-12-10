from datetime import datetime, time

from django.utils import timezone

from ecocash_pos.reconcile import LedgerRow, reconcile

from . import conf
from .models import Transaction


def ledger_rows(queryset):
    for t in queryset:
        yield LedgerRow(
            id=str(t.id), kind=t.kind, status=t.status, amount=t.amount, currency=t.currency,
            reference=t.ecocash_reference, original_reference=t.original.ecocash_reference if t.original_id else "",
            sale_ref=t.sale_ref, scope=t.scope, msisdn=t.msisdn, at=t.created_at,
        )


def run(date_from, date_to, *, merchant=None, scope=None, sales=None):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    end = timezone.make_aware(datetime.combine(date_to, time.max), tz)
    qs = Transaction.objects.filter(created_at__range=(start, end)).select_related("original")
    if merchant:
        qs = qs.filter(merchant=merchant)
    if scope:
        qs = qs.filter(scope=scope)
    if sales is None:
        provider = conf.resolve(conf.get("SALES_PROVIDER"))
        sales = provider(date_from, date_to, scope) if provider else []
    return reconcile(ledger_rows(qs), sales, now=timezone.now())
