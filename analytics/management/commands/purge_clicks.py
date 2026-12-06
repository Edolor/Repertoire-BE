from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from analytics.models import Click


class Command(BaseCommand):
    help = "Delete heatmap clicks older than ANALYTICS_RETENTION_DAYS."

    def handle(self, *args, **opts):
        cutoff = timezone.now() - timedelta(days=settings.ANALYTICS_RETENTION_DAYS)
        n, _ = Click.objects.filter(created_at__lt=cutoff).delete()
        self.stdout.write(f"deleted {n} click(s) older than {cutoff:%Y-%m-%d}")
