from django.core.management.base import BaseCommand, CommandError

from ecocash_pos.django import conf
from ecocash_pos.django.models import Merchant


class Command(BaseCommand):
    help = "Encrypt existing plaintext EcoCash merchant passwords and PINs at rest."

    def handle(self, *args, **options):
        if not conf.get("SECRET_KEY"):
            raise CommandError("Set ECOCASH_POS['SECRET_KEY'] before encrypting merchant credentials.")
        try:
            from cryptography.fernet import Fernet  # noqa: F401
        except ImportError as exc:
            raise CommandError("Install ecocash-pos[crypto] before encrypting merchant credentials.") from exc

        updated = 0
        for merchant in Merchant.objects.all().iterator():
            # Reading decrypts already-encrypted values. Saving only these fields
            # encrypts plaintext values and safely re-encrypts existing values.
            merchant.save(update_fields=["password", "merchant_pin"])
            updated += 1
        self.stdout.write(self.style.SUCCESS(f"Encrypted credentials for {updated} merchant(s)."))
