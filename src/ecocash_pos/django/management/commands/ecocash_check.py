import json

from django.core.management.base import BaseCommand, CommandError

from ecocash_pos.django.models import Transaction
from ecocash_pos.django.services import PaymentService


class Command(BaseCommand):
    help = "Show a ledger row and run a live lookup against EcoCash."

    def add_arguments(self, parser):
        parser.add_argument("txn_id", nargs="?")

    def handle(self, *args, txn_id=None, **opts):
        out = self.stdout.write
        if not txn_id:
            for t in Transaction.objects.select_related("merchant")[:5]:
                out(f"{t.id}  {t.created_at:%Y-%m-%d %H:%M:%S}  {t.kind:8} {t.status:9} {t.currency} {t.amount}  {t.merchant.merchant_code}")
            return
        try:
            txn = Transaction.objects.select_related("merchant").get(pk=txn_id)
        except (Transaction.DoesNotExist, ValueError):
            raise CommandError("No such transaction.") from None
        out(f"ledger: {txn.kind} {txn.status} ref={txn.ecocash_reference!r} correlator={txn.correlator} review={txn.needs_review}")
        for e in txn.events.all():
            out(f"  {e.at:%H:%M:%S} {e.from_status} -> {e.to_status} via {e.source}")
        if txn.is_charge:
            txn = PaymentService(txn.merchant).refresh(txn)
            out(f"after lookup: {txn.status}")
            out(f"raw: {json.dumps(txn.raw_response)}")
