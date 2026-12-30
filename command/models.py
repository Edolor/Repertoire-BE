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
    # What changed (or would, on a dry run), per source.
    changes = models.JSONField(default=dict, blank=True, db_default={})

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


class Heartbeat(models.Model):
    """When a scheduled job last finished well.

    Jobs that run outside a request (the backup, the click purge) touch
    their row on success. The console's Health page reads the age: a job
    that stopped running leaves an old time behind instead of an error
    nobody sees.
    """

    BACKUP = "backup"
    PURGE_CLICKS = "purge_clicks"
    NAMES = (
        (BACKUP, "backup"),
        (PURGE_CLICKS, "purge_clicks"),
    )

    name = models.CharField(max_length=32, primary_key=True, choices=NAMES)
    last_ok_at = models.DateTimeField()
    # A short line from the job, such as how many rows it deleted.
    last_detail = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.name} ok at {self.last_ok_at:%Y-%m-%d %H:%M}"


class HealthSample(models.Model):
    """One health check's answer at one moment, taken every hour, so the
    Health page can say since when something has been wrong."""

    name = models.CharField(max_length=40)
    status = models.CharField(max_length=7)
    detail = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["name", "-at"], name="command_health_name_at")]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.name} {self.status}"
