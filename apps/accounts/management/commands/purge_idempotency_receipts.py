from django.core.management.base import BaseCommand

from apps.accounts.idempotency import purge_expired_receipts


class Command(BaseCommand):
    help = 'Purge expired v2 command receipts. Retained creation identities are preserved.'

    def handle(self, *args, **options):
        self.stdout.write(str(purge_expired_receipts()))
