from django.db import transaction
from rest_framework import mixins, viewsets
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from about.models import Experience, Honour
from contact.models import Contact

from .audit import record, snapshot
from .authentication import CloudflareAccessAuthentication
from .models import AuditEntry
from .serializers import ContactSerializer, ExperienceSerializer, HonourSerializer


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

    def perform_create(self, serializer):
        with transaction.atomic():
            instance = serializer.save()
            record(self.request, AuditEntry.CREATE, instance, None)

    def perform_update(self, serializer):
        with transaction.atomic():
            before = snapshot(serializer.instance)
            instance = serializer.save()
            # A save that changed nothing (marking a read message read
            # again, say) leaves no entry.
            if snapshot(instance) != before:
                record(self.request, AuditEntry.UPDATE, instance, before)

    def perform_destroy(self, instance):
        with transaction.atomic():
            # Recorded first: after delete() the instance has no primary key.
            record(self.request, AuditEntry.DELETE, instance, snapshot(instance))
            instance.delete()


class ExperienceViewSet(ConsoleAPIView, AuditedWritesMixin, viewsets.ModelViewSet):
    queryset = Experience.objects.order_by("-start_date")
    serializer_class = ExperienceSerializer


class HonourViewSet(ConsoleAPIView, AuditedWritesMixin, viewsets.ModelViewSet):
    queryset = Honour.objects.order_by("-issue_date")
    serializer_class = HonourSerializer
    # Multipart carries the banner image.
    parser_classes = [JSONParser, MultiPartParser, FormParser]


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
    PATCH {"read": true|false} is the only change allowed."""

    queryset = Contact.objects.order_by("-created")
    serializer_class = ContactSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]
