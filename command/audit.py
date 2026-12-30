"""The console's audit log: one AuditEntry per write, with the row as it
was before and after."""
import uuid
from datetime import date, datetime, time

from django.db.models.fields.files import FieldFile
from django.forms.models import model_to_dict

from .models import AuditEntry


def _plain(value):
    # JSONField can't store dates, files or UUIDs as they come off a model.
    if isinstance(value, FieldFile):
        return value.name or None
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


# Models whose snapshots keep only the listed fields. A contact message is
# the visitor's own words and address: once deleted it must not live on in
# the log, so only its id, timestamps and which box it was in are kept.
SNAPSHOT_FIELDS = {
    "contact.contact": ["id", "created", "read_at", "is_spam", "deleted_at"],
    # The curation switch is all the console changes; the chunk text and its
    # 768-number vector would only bloat the log.
    "assistant.document": ["id", "source_url", "is_embedded"],
    # The output is the command's log, which the run row already keeps.
    "command.ingestrun": ["id", "started_at", "status", "started_by", "dry_run"],
}


def snapshot(instance):
    fields = SNAPSHOT_FIELDS.get(instance._meta.label_lower)
    data = model_to_dict(instance, fields=fields)
    return {name: _plain(value) for name, value in data.items()}


def record(request, action, instance, before):
    """Log a write. Call it inside the same transaction as the write, and
    before a delete, while the instance still has its primary key."""
    return AuditEntry.objects.create(
        actor_email=request.user.email,
        action=action,
        model=instance._meta.label_lower,
        object_id=str(instance.pk),
        before=before,
        after=None if action == AuditEntry.DELETE else snapshot(instance),
    )
