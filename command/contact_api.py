"""Messages from the public contact form: an inbox, a spam box and a bin."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from contact.models import Contact

from .audit import record, snapshot
from .base import AuditedWritesMixin, ConsoleAPIView
from .models import AuditEntry
from .serializers import ContactSerializer

# Every message is in exactly one box.
BOXES = {
    "inbox": Q(is_spam=False, deleted_at=None),
    "spam": Q(is_spam=True, deleted_at=None),
    "bin": Q(deleted_at__isnull=False),
}

# What each bulk action does: the field, and whether it ends up set.
ACTIONS = {
    "read": ("read_at", True),
    "unread": ("read_at", False),
    "spam": ("is_spam", True),
    "not_spam": ("is_spam", False),
    "bin": ("deleted_at", True),
    "restore": ("deleted_at", False),
}


class BulkSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False, max_length=200)
    action = serializers.ChoiceField(choices=list(ACTIONS))


def apply_action(request, contact, name):
    """Do one action to a locked message and log it. Returns False, and logs
    nothing, if the message was already that way: a message read or binned
    twice keeps its first time."""
    field, on = ACTIONS[name]
    if bool(getattr(contact, field)) == on:
        return False
    before = snapshot(contact)
    if field == "is_spam":
        contact.is_spam = on
    else:
        setattr(contact, field, timezone.now() if on else None)
    contact.save(update_fields=[field])
    record(request, AuditEntry.UPDATE, contact, before)
    return True


class ContactViewSet(
    ConsoleAPIView,
    AuditedWritesMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Messages come in through the public form, so there is no create.

    GET ?box=inbox|spam|bin lists one box; a single message is found in any.
    PATCH takes read and is_spam. DELETE moves a message to the bin, and one
    that is already there is deleted for good.
    """

    queryset = Contact.objects.order_by("-created")
    serializer_class = ContactSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        box = request.query_params.get("box", "").strip() or "inbox"
        if box not in BOXES:
            raise ValidationError({"box": f"Use one of: {', '.join(BOXES)}."})
        rows = self.get_queryset().filter(BOXES[box])
        return Response(self.get_serializer(rows, many=True).data)

    def destroy(self, request, *args, **kwargs):
        seen = self.get_object()
        with transaction.atomic():
            contact = self._lock(seen)
            # For good only if it was in the bin both when this request
            # arrived and now. The second half of a double click finds the
            # message binned by the first, and must not finish it off.
            if seen.deleted_at and contact.deleted_at:
                record(request, AuditEntry.DELETE, contact, snapshot(contact))
                contact.delete()
                return Response(status=status.HTTP_204_NO_CONTENT)
            apply_action(request, contact, "bin")
        return Response(self.get_serializer(contact).data)

    @action(detail=True, methods=["post"])
    def restore(self, request, *args, **kwargs):
        with transaction.atomic():
            contact = self._lock(self.get_object())
            apply_action(request, contact, "restore")
        return Response(self.get_serializer(contact).data)

    @action(detail=False, methods=["post"])
    def bulk(self, request, *args, **kwargs):
        data = BulkSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        ids, name = data.validated_data["ids"], data.validated_data["action"]
        with transaction.atomic():
            # Locked in one fixed order, so two of these at once can't each
            # hold a row the other is waiting for.
            rows = Contact.objects.select_for_update().filter(pk__in=ids).order_by("pk")
            changed = {row.pk for row in list(rows) if apply_action(request, row, name)}
        # In the order they were sent, each once.
        return Response({"changed": [pk for pk in dict.fromkeys(ids) if pk in changed]})
