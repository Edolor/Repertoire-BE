from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from base import alerts
from command.health import FAILING, latest_samples, run_checks
from command.models import HealthSample

KEEP = timedelta(days=90)


def alert_owner(changed):
    """One alert for the run, however many checks changed in it."""
    lines = [f"{check['label']}: {was} to {check['status']}. {check['detail']}" for check, was in changed]
    alerts.send("Site health changed", "\n".join(lines), path="/health")


class Command(BaseCommand):
    help = (
        "Run the Health page's checks and store each answer, so the page can "
        "say since when something has been wrong. Wire as an hourly cron. "
        "Deletes samples older than 90 days."
    )

    def handle(self, *args, **opts):
        now = timezone.now()
        # Read before this run's rows go in, to compare against.
        before = latest_samples()
        checks = run_checks(now)["checks"]
        HealthSample.objects.bulk_create(
            HealthSample(name=c["id"], status=c["status"], detail=c["detail"][:300], at=now)
            for c in checks
        )
        HealthSample.objects.filter(at__lt=now - KEEP).delete()
        self.stdout.write(f"{now:%Y-%m-%d %H:%M} stored {len(checks)} samples")

        # A check with no earlier sample is new, not changed.
        changed = [
            (c, before[c["id"]].status)
            for c in checks
            if c["id"] in before
            and c["status"] != before[c["id"]].status
            and FAILING in (c["status"], before[c["id"]].status)
        ]
        if changed:
            alert_owner(changed)
