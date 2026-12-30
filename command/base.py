"""What every console view shares: who gets in, and the audited write."""
from datetime import date

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .audit import record, snapshot
from .authentication import CloudflareAccessAuthentication
from .models import AuditEntry


class ConsoleHeaderRequired(BasePermission):
    """Writes must carry X-Console: 1.

    The browser sends the Cloudflare Access cookie on its own, so a form on
    another site could post through it. A cross-site form can't set a
    custom header, and a script on another origin needs a CORS preflight
    to send one. The CORS settings don't list X-Console, so that fails.
    """

    message = "missing console header"

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        return request.headers.get("X-Console") == "1"


class ConsoleAPIView:
    """Mix into every console view, ahead of the DRF base class.

    Only the owner, signed in through Cloudflare Access, gets through.
    No throttling: Access already stands in front of these routes.
    """

    authentication_classes = [CloudflareAccessAuthentication]
    permission_classes = [IsAdminUser, ConsoleHeaderRequired]
    throttle_classes = []


class WhoAmIView(ConsoleAPIView, APIView):
    def get(self, request):
        return Response({"email": request.user.email})


class AuditedWritesMixin:
    """Each write and its audit entry commit together or not at all."""

    def _lock(self, instance):
        # The view loaded its row before this transaction opened, so another
        # request may have changed or deleted it since. Read it again under
        # a row lock: a concurrent write on the same row waits here, and the
        # audit entry describes the row as it really was.
        try:
            return self.get_queryset().select_for_update().get(pk=instance.pk)
        except ObjectDoesNotExist:
            raise NotFound()

    def perform_create(self, serializer):
        with transaction.atomic():
            instance = serializer.save()
            record(self.request, AuditEntry.CREATE, instance, None)

    def perform_update(self, serializer):
        with transaction.atomic():
            # Saved through the serializer onto the locked row, so fields the
            # request did not send keep their current values too.
            serializer.instance = self._lock(serializer.instance)
            before = snapshot(serializer.instance)
            instance = serializer.save()
            # A save that changed nothing (marking a read message read
            # again, say) leaves no entry.
            if snapshot(instance) != before:
                record(self.request, AuditEntry.UPDATE, instance, before)

    def perform_destroy(self, instance):
        with transaction.atomic():
            # Of two DELETEs racing on one row, the second finds it gone
            # here and answers 404 instead of logging a second delete.
            instance = self._lock(instance)
            # Recorded first: after delete() the instance has no primary key.
            record(self.request, AuditEntry.DELETE, instance, snapshot(instance))
            instance.delete()


def day_param(request, name):
    value = request.query_params.get(name, "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError({name: "Use a date like 2026-12-05."})
