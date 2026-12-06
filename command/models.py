import uuid

from django.db import models
from django.utils import timezone


class AuditEntry(models.Model):
    """One console write: who made it, to what, and the row before and after."""

    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    ACTIONS = (
        (CREATE, "create"),
        (UPDATE, "update"),
        (DELETE, "delete"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    at = models.DateTimeField(default=timezone.now)
    actor_email = models.CharField(max_length=254)
    action = models.CharField(max_length=6, choices=ACTIONS)
    # app_label.model_name, e.g. "about.experience"
    model = models.CharField(max_length=50)
    object_id = models.CharField(max_length=64)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-at"]
        verbose_name_plural = "audit entries"

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.actor_email} {self.action} {self.model} {self.object_id}"


class IngestRun(models.Model):
    """One run of ingest_site started from the console.

    At most one runs at a time: the database refuses a second row whose
    status is running.
    """

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STATUSES = (
        (RUNNING, "running"),
        (SUCCEEDED, "succeeded"),
        (FAILED, "failed"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=9, choices=STATUSES, default=RUNNING)
    started_by = models.CharField(max_length=254)
    # A dry run lists what would change and changes nothing.
    dry_run = models.BooleanField(default=False)
    output = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["status"],
                condition=models.Q(status="running"),
                name="command_one_running_ingest",
            )
        ]

    def __str__(self):
        return f"{self.started_at:%Y-%m-%d %H:%M} ingest {self.status}"
