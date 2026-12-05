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


def snapshot(instance):
    return {name: _plain(value) for name, value in model_to_dict(instance).items()}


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
