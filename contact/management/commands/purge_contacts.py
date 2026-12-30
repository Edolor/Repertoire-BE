from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from contact.models import Contact

BIN_DAYS = 30


class Command(BaseCommand):
    help = f"Delete for good the contact messages binned over {BIN_DAYS} days ago."

    def handle(self, *args, **opts):
        cutoff = timezone.now() - timedelta(days=BIN_DAYS)
        n, _ = Contact.objects.filter(deleted_at__lt=cutoff).delete()
        self.stdout.write(f"deleted {n} message(s) binned before {cutoff:%Y-%m-%d}")
