"""The audit log as something to read, and undoing a write from it."""
import uuid

from django.apps import apps
from django.db import connection, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.text import Truncator
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant.models import Document, Message

from .audit import SNAPSHOT_FIELDS, record, snapshot
from .base import ConsoleAPIView
from .conversations import with_question
from .models import AuditEntry
from .revalidate import notify_about_changed
from .serializers import AuditFilterSerializer

PAGE_SIZE = 50
QUESTION_LENGTH = 140

# Which part of the console each logged model belongs to.
AREAS = {
    "about.experience": "about",
    "about.honour": "about",
    "contact.contact": "contact",
    "assistant.document": "documents",
    "assistant.message": "documents",
    "command.ingestrun": "documents",
}

# The field an About row is known by.
TITLE_FIELDS = {"about.experience": "institution", "about.honour": "title"}
# These rows have no name of their own to show.
TITLES = {
    "contact.contact": "Message",
    "assistant.message": "Answer review",
    "command.ingestrun": "Re-ingest",
}

LABELS = {
    "sub_about": "More about it",
    "certification_no": "Certification number",
    "read_at": "Read",
    "is_spam": "Spam",
    "deleted_at": "In the bin",
    "is_embedded": "Used by the assistant",
}

# Set by the system, never by the owner.
QUIET_FIELDS = {"id", "created", "created_at"}


class CannotRestore(Exception):
    """Its message is shown to the owner."""


def _title(entry, documents):
    if entry.model in TITLES:
        return TITLES[entry.model]
    row = {**(entry.before or {}), **(entry.after or {})}
    if entry.model == "assistant.document":
        return documents.get(entry.object_id) or row.get("source_url") or "Document"
    return row.get(TITLE_FIELDS[entry.model]) or "Untitled"


def _changes(entry):
    before, after = entry.before or {}, entry.after or {}
    fields = {f.name: f for f in apps.get_model(entry.model)._meta.fields}
    # In the model's order, as the form shows them: Postgres keeps JSON keys
    # in an order of its own. A field since dropped comes last.
    logged = {**before, **after}
    names = [n for n in [*fields, *(logged.keys() - fields.keys())]
             if n in logged and n not in QUIET_FIELDS]
    # Again here, not only when the entry is written: nothing a visitor typed
    # may show, whatever an old entry holds.
    if entry.model in SNAPSHOT_FIELDS:
        names = [n for n in names if n in SNAPSHOT_FIELDS[entry.model]]

    def shown(name, value):
        # "work" rather than the stored "w".
        choices = dict(fields[name].flatchoices) if name in fields else {}
        return choices.get(value, value)

    return [
        {
            "field": name,
            "label": LABELS.get(name) or name.replace("_", " ").capitalize(),
            "before": shown(name, before.get(name)),
            "after": shown(name, after.get(name)),
        }
        for name in names
        # Empty text and nothing at all look the same on the page.
        if (before.get(name) or None) != (after.get(name) or None)
    ]


def _why_not(entry, documents):
    """Why an entry can't be restored, in plain words. Empty if it can."""
    if entry.model == "contact.contact":
        return "The log keeps nothing of a message. Change it on the Contact page instead."
    if entry.model == "assistant.document":
        if entry.object_id not in documents:
            return "This text is no longer in the assistant's documents."
    elif AREAS.get(entry.model) != "about":
        return "This is a record of something that ran or was reviewed, so there is nothing to put back."
    if not entry.before:
        return "This is where the entry was added, so there is nothing earlier to go back to."
    return ""


def _documents_in(entries):
    """{id: title} of the documents these entries are about that still exist."""
    ids = {e.object_id for e in entries if e.model == "assistant.document"}
    if not ids:
        return {}
    return {str(pk): title for pk, title in
            Document.objects.filter(pk__in=ids).values_list("pk", "title")}


def _answers_in(entries):
    """{id: what to show} of the answers whose review these entries are about.
    Read from the conversation each time: the log itself keeps nothing the
    visitor typed, so once the conversation is gone so is this."""
    ids = {e.object_id for e in entries if e.model == "assistant.message"}
    if not ids:
        return {}
    answers = with_question(Message.objects.filter(pk__in=ids))
    return {
        str(pk): {
            "conversation": str(conversation),
            "question": Truncator(question or "").chars(QUESTION_LENGTH),
        }
        for pk, conversation, question in answers.values_list("pk", "conversation_id", "question")
    }


class AuditView(ConsoleAPIView, APIView):
    """GET: the log, newest first, a page at a time. ?area= picks one part of
    the console, ?model= and ?object_id= one row, ?before= the next page."""

    def get(self, request):
        filters = AuditFilterSerializer(data=request.query_params.dict())
        filters.is_valid(raise_exception=True)
        area, model, object_id, before = (
            filters.validated_data[name] for name in ("area", "model", "object_id", "before")
        )
        if area and area not in AREAS.values():
            raise ValidationError({"area": f"Use one of: {', '.join(dict.fromkeys(AREAS.values()))}."})
        if model and model not in AREAS:
            raise ValidationError({"model": f"Use one of: {', '.join(AREAS)}."})
        if object_id and not model:
            raise ValidationError({"model": "An object_id needs its model too."})

        rows = AuditEntry.objects.filter(
            model__in=[m for m, a in AREAS.items() if area in ("", a) and model in ("", m)]
        )
        if object_id:
            rows = rows.filter(object_id=object_id)
        if before:
            last = self._last_seen(before)
            # Entries of one bulk change can share a moment, so the id
            # settles their order.
            rows = rows.filter(Q(at__lt=last.at) | Q(at=last.at, pk__lt=last.pk))

        entries = list(rows.order_by("-at", "-pk")[: PAGE_SIZE + 1])
        more, entries = len(entries) > PAGE_SIZE, entries[:PAGE_SIZE]
        documents, answers = _documents_in(entries), _answers_in(entries)
        return Response({
            "results": [self._row(entry, documents, answers) for entry in entries],
            "next": str(entries[-1].pk) if more else None,
        })

    def _last_seen(self, cursor):
        # The cursor is the last entry of the page before. Entries are never
        # deleted, so it is always there to continue from.
        try:
            return AuditEntry.objects.get(pk=uuid.UUID(cursor))
        except (ValueError, AuditEntry.DoesNotExist):
            raise ValidationError({"before": "Use the next value of the page before."})

    def _row(self, entry, documents, answers):
        why_not = _why_not(entry, documents)
        row = {
            "id": entry.pk,
            "at": entry.at,
            "actor_email": entry.actor_email,
            "action": entry.action,
            "area": AREAS[entry.model],
            "model": entry.model,
            "object_id": entry.object_id,
            "title": _title(entry, documents),
            "changes": _changes(entry),
            "can_restore": not why_not,
            "why_not": why_not,
        }
        if entry.model == "assistant.message":
            row |= answers.get(entry.object_id, {"conversation": None, "question": ""})
        return row


class AuditRestoreView(ConsoleAPIView, APIView):
    """POST: put a row back to how it was before this entry, whatever has
    happened to it since. The restore is logged like any other write."""

    def post(self, request, pk):
        entry = get_object_or_404(AuditEntry, pk=pk)
        try:
            with transaction.atomic():
                restore(request, entry)
        except CannotRestore as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response({
            "restored": {"model": entry.model, "object_id": entry.object_id},
            # After the commit, so the site fetches the restored row. Only
            # About rows are on that page.
            "revalidated": AREAS[entry.model] == "about" and notify_about_changed(),
        })


def restore(request, entry):
    why_not = _why_not(entry, _documents_in([entry]))
    if why_not:
        raise CannotRestore(why_not)

    model = apps.get_model(entry.model)
    instance = _locked(model, entry.object_id)
    if instance is None and model is Document:
        # Gone since the check above.
        raise CannotRestore(_why_not(entry, {}))
    if instance is None:
        # No other insert into the table from here to the commit: a second
        # restore of this row waits, then finds it, and nobody is handed an
        # id while the sequence is being moved.
        with connection.cursor() as cursor:
            cursor.execute(
                f"LOCK TABLE {connection.ops.quote_name(model._meta.db_table)}"
                " IN SHARE ROW EXCLUSIVE MODE"
            )
        instance = _locked(model, entry.object_id)

    found = instance is not None
    before = snapshot(instance) if found else None
    if not found:
        instance = model(pk=model._meta.pk.to_python(entry.object_id))
    names = []
    for field in model._meta.concrete_fields:
        # Entries outlive the columns of their day: what this one does not
        # hold stays as it is.
        if field.primary_key or field.name not in entry.before:
            continue
        if model is Document and field.name != "is_embedded":
            continue
        setattr(instance, field.name, field.to_python(entry.before[field.name]))
        names.append(field.name)

    if not found:
        instance.save(force_insert=True)
        _move_sequence_past(model, instance.pk)
        record(request, AuditEntry.CREATE, instance, None)
    elif snapshot(instance) != before:
        instance.save(update_fields=names)
        record(request, AuditEntry.UPDATE, instance, before)


def _locked(model, pk):
    rows = model.objects.select_for_update().filter(pk=pk)
    if model is Document:
        # Its text and vector are large and are not touched.
        rows = rows.only("id", *SNAPSHOT_FIELDS["assistant.document"])
    return rows.first()


def _move_sequence_past(model, pk):
    # An id given by hand does not move the sequence. It is normally past it
    # already, but a database rebuilt from a dump starts from the highest id
    # in the dump, which can be below that of a row deleted earlier. nextval
    # stands in for reading the current value and skips one id, which is
    # harmless.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT setval(s.name, GREATEST(nextval(s.name), %s))"
            " FROM (SELECT pg_get_serial_sequence(%s, %s)::regclass AS name) s",
            [pk, connection.ops.quote_name(model._meta.db_table), model._meta.pk.column],
        )
