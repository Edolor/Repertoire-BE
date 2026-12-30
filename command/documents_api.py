"""What the assistant reads: its sources, their chunks, and re-ingest runs."""
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant.models import Document

from . import ingest
from .audit import record, snapshot
from .base import AuditedWritesMixin, ConsoleAPIView
from .models import AuditEntry, IngestRun
from .serializers import DocumentSerializer, IngestRunSerializer, SourceSwitchSerializer


class DocumentSourcesView(ConsoleAPIView, APIView):
    """GET: one row per source with its chunk counts.
    POST {source_url, is_embedded}: switch every chunk of a source."""

    def get(self, request):
        rows = (
            Document.objects.values("source_url")
            .annotate(
                title=Max("title"),
                chunks=Count("id"),
                embedded=Count("id", filter=Q(is_embedded=True)),
                without_vector=Count("id", filter=Q(embedding__isnull=True)),
                updated_at=Max("updated_at"),
            )
            .order_by("source_url")
        )
        return Response(list(rows))

    def post(self, request):
        data = SourceSwitchSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        url, flag = data.validated_data["source_url"], data.validated_data["is_embedded"]
        if not Document.objects.filter(source_url=url).exists():
            raise NotFound("No documents come from that source.")
        with transaction.atomic():
            changing = list(
                Document.objects.select_for_update()
                .filter(source_url=url)
                .exclude(is_embedded=flag)
                .only("id", "source_url", "is_embedded")
            )
            for document in changing:
                before = snapshot(document)
                document.is_embedded = flag
                record(request, AuditEntry.UPDATE, document, before)
            Document.objects.filter(pk__in=[d.pk for d in changing]).update(is_embedded=flag)
        return Response({"source_url": url, "is_embedded": flag, "changed": len(changing)})


class DocumentViewSet(
    ConsoleAPIView,
    AuditedWritesMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """The chunks of one source (?source= is required), and PATCH
    {"is_embedded": true|false} on one chunk. Documents come from
    ingest_site, so there is no create or delete."""

    queryset = Document.objects.defer("embedding").order_by("source_url", "id")
    serializer_class = DocumentSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def list(self, request, *args, **kwargs):
        source = request.query_params.get("source", "").strip()
        if not source:
            raise ValidationError({"source": "Choose a source."})
        # has_vector needs the vector column, so it is read for these rows.
        rows = Document.objects.filter(source_url=source).order_by("id")
        return Response(self.get_serializer(rows, many=True).data)


class IngestRunViewSet(
    ConsoleAPIView,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """POST {"dry_run": false} starts ingest_site in the background; 409
    while another run is going. GET lists the latest runs with output."""

    queryset = IngestRun.objects.order_by("-started_at")
    serializer_class = IngestRunSerializer
    LIST_LIMIT = 20

    def list(self, request, *args, **kwargs):
        ingest.close_stale()
        rows = self.get_queryset()[: self.LIST_LIMIT]
        return Response(self.get_serializer(rows, many=True).data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ingest.close_stale()
        try:
            with transaction.atomic():
                run = serializer.save(started_by=request.user.email)
                record(request, AuditEntry.CREATE, run, None)
        except IntegrityError:
            return Response(
                {"detail": "A re-ingest is already running."},
                status=status.HTTP_409_CONFLICT,
            )
        # Committed above, so the thread sees the row.
        ingest.launch(run.pk)
        return Response(self.get_serializer(run).data, status=status.HTTP_201_CREATED)
