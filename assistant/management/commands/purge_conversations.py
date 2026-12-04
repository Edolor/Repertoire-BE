"""
Retention. Deletes conversations (and their messages, via cascade) older
than ASSISTANT_RETENTION_DAYS. Wire as a daily cron. Keeps the data
footprint small and the demo privacy-light (anonymous, redacted, bounded).
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from assistant.models import Conversation


class Command(BaseCommand):
    help = "Purge conversations older than the retention window."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        cutoff = timezone.now() - timedelta(
            days=settings.ASSISTANT_RETENTION_DAYS
        )
        qs = Conversation.objects.filter(created_at__lt=cutoff)
        n = qs.count()
        if opts["dry_run"]:
            self.stdout.write(f"DRY-RUN would delete {n} conversation(s)")
            return
        qs.delete()
        self.stdout.write(
            self.style.SUCCESS(f"deleted {n} conversation(s) before {cutoff}")
        )
