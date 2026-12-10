from django.core.management.base import BaseCommand

from ecocash_pos.django.services import sweep


class Command(BaseCommand):
    help = "Re-check pending charges and late approvals, expire stale ones."

    def handle(self, *args, **opts):
        stats = sweep()
        self.stdout.write(" ".join(f"{k}={v}" for k, v in stats.items()))
