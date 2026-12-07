from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from analytics.models import Click
from command.heartbeat import beat
from command.models import Heartbeat


class Command(BaseCommand):
    help = "Delete heatmap clicks older than ANALYTICS_RETENTION_DAYS."

    def handle(self, *args, **opts):
        cutoff = timezone.now() - timedelta(days=settings.ANALYTICS_RETENTION_DAYS)
        n, _ = Click.objects.filter(created_at__lt=cutoff).delete()
        # After the delete, so the Health page only hears of runs that worked.
        beat(Heartbeat.PURGE_CLICKS, f"deleted {n} {'click' if n == 1 else 'clicks'}")
        self.stdout.write(f"deleted {n} click(s) older than {cutoff:%Y-%m-%d}")
