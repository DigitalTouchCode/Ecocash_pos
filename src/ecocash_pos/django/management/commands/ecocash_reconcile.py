import sys
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from ecocash_pos.django import reconcile


class Command(BaseCommand):
    help = "Cross-check the EcoCash ledger against the sales provider."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="date_from")
        parser.add_argument("--to", dest="date_to")
        parser.add_argument("--scope")
        parser.add_argument("--csv", action="store_true")

    def handle(self, *args, date_from=None, date_to=None, scope=None, csv=False, **opts):
        try:
            start = date.fromisoformat(date_from) if date_from else date.today()
            end = date.fromisoformat(date_to) if date_to else start
        except ValueError:
            raise CommandError("Dates must look like 2026-12-02") from None
        report = reconcile.run(start, end, scope=scope)
        if csv:
            sys.stdout.write(report.to_csv())
            return
        for currency, s in report.summary.items():
            self.stdout.write(f"{currency}: charged {s.charged} refunded {s.refunded} net {s.net} books {s.books} difference {s.difference}")
        for issue in report.issues:
            self.stdout.write(f"{issue.code}: {issue.message} ({issue.ledger_id or issue.sale_ref})")
        if report.clean:
            self.stdout.write("No issues.")
