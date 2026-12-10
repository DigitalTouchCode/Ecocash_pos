from django.core.management.base import BaseCommand, CommandError

from ecocash_pos.django.models import Merchant
from ecocash_pos.django.services import build_client
from ecocash_pos.golive import GoLiveKit


class Command(BaseCommand):
    help = "Run TC001 to TC006 against the sandbox and write the evidence."

    def add_arguments(self, parser):
        parser.add_argument("merchant_id")
        parser.add_argument("msisdn")
        parser.add_argument("--csv")
        parser.add_argument("--xlsx")

    def handle(self, *args, merchant_id, msisdn, csv=None, xlsx=None, **opts):
        try:
            merchant = Merchant.objects.get(pk=merchant_id)
        except (Merchant.DoesNotExist, ValueError):
            raise CommandError("No such merchant.") from None
        if merchant.environment != "sandbox":
            raise CommandError("Go live evidence runs against the sandbox only.")

        def prompt(case):
            if case.api == "Charge":
                input(f"{case.id}: enter PIN {case.pin} on the phone when prompted, then press Enter to send: ")

        report = GoLiveKit(build_client(merchant), msisdn, before_charge=prompt).run()
        for row in report.rows():
            self.stdout.write(" | ".join(str(c) for c in row))
        if csv:
            report.to_csv(csv)
        if xlsx:
            report.to_xlsx(xlsx)
