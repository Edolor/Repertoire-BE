"""Record that a scheduled job finished well, for the Health page."""
import logging

from django.utils import timezone

from .models import Heartbeat

logger = logging.getLogger(__name__)


def record(name: str, detail: str = "") -> Heartbeat:
    """Touch the job's row. Raises if the database refuses."""
    beat, _ = Heartbeat.objects.update_or_create(
        name=name,
        defaults={"last_ok_at": timezone.now(), "last_detail": detail[:200]},
    )
    return beat


def beat(name: str, detail: str = "") -> bool:
    """record(), for a job whose own work is already done: a failure here
    is logged and never turns that job into a failed one."""
    try:
        record(name, detail)
        return True
    except Exception:
        logger.exception("could not record the %s heartbeat", name)
        return False
