"""The About page's entries."""
from rest_framework import status, viewsets
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from about.models import Experience, Honour

from .base import AuditedWritesMixin, ConsoleAPIView
from .revalidate import notify_about_changed
from .serializers import ExperienceSerializer, HonourSerializer


class RefreshesAboutMixin:
    """After an About write, ask the public site to rebuild /about.

    These run once perform_* has returned, so the write's transaction has
    committed and the site fetches the new data. The answer goes back as
    "revalidated" so the console can say whether the page is live yet.
    Deletes answer 200 with that flag instead of an empty 204.
    """

    def create(self, request, *args, **kwargs):
        response = super().create(request, *args, **kwargs)
        response.data["revalidated"] = notify_about_changed()
        return response

    def update(self, request, *args, **kwargs):
        # PATCH comes through here too. An update that changed nothing
        # still asks; a spare refresh is harmless.
        response = super().update(request, *args, **kwargs)
        response.data["revalidated"] = notify_about_changed()
        return response

    def destroy(self, request, *args, **kwargs):
        super().destroy(request, *args, **kwargs)
        return Response({"revalidated": notify_about_changed()}, status=status.HTTP_200_OK)


class ExperienceViewSet(
    ConsoleAPIView, RefreshesAboutMixin, AuditedWritesMixin, viewsets.ModelViewSet
):
    queryset = Experience.objects.order_by("-start_date")
    serializer_class = ExperienceSerializer


class HonourViewSet(
    ConsoleAPIView, RefreshesAboutMixin, AuditedWritesMixin, viewsets.ModelViewSet
):
    queryset = Honour.objects.order_by("-issue_date")
    serializer_class = HonourSerializer
    # Multipart carries the banner image.
    parser_classes = [JSONParser, MultiPartParser, FormParser]
