import logging
import os
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.utils import timezone

from command.health import FAILING, latest_samples, run_checks
from command.models import HealthSample

logger = logging.getLogger(__name__)

KEEP = timedelta(days=90)


def mail_owner(changed):
    """One mail for the run, however many checks changed in it."""
    lines = [f"{check['label']}: {was} to {check['status']}. {check['detail']}" for check, was in changed]
    try:
        # The address contact/mail.py sends the owner's notifications to.
        owner = os.getenv("PERSONAL_EMAIL")
        if not owner:
            raise ValueError("PERSONAL_EMAIL is not set")
        send_mail("Site health changed", "\n".join(lines), settings.EMAIL_HOST_USER, [owner])
    except Exception:
        # The samples are stored and the Health page shows the change, so a
        # refused mail must not fail the job.
        logger.exception("could not mail the health change")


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

        if not settings.HEALTH_ALERT_EMAILS:
            return
        # A check with no earlier sample is new, not changed.
        changed = [
            (c, before[c["id"]].status)
            for c in checks
            if c["id"] in before
            and c["status"] != before[c["id"]].status
            and FAILING in (c["status"], before[c["id"]].status)
        ]
        if changed:
            mail_owner(changed)
