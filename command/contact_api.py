"""Messages from the public contact form."""
from rest_framework import mixins, viewsets

from contact.models import Contact

from .base import AuditedWritesMixin, ConsoleAPIView
from .serializers import ContactSerializer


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
