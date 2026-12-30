"""What the assistant reads: its sources, their chunks, and re-ingest runs."""
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant.models import Document

from . import ingest
from .audit import record, snapshot
from .base import AuditedWritesMixin, ConsoleAPIView
from .models import AuditEntry, IngestRun
from .serializers import (
    DocumentFilterSerializer,
    DocumentSerializer,
    DocumentSwitchSerializer,
    IngestRunSerializer,
    SourceSwitchSerializer,
)


def switch(request, documents, flag):
    """Set the switch on these chunks, one audit entry each. Returns the ids
    of the ones that were the other way round."""
    with transaction.atomic():
        changing = list(
            documents.select_for_update()
            .exclude(is_embedded=flag)
            .only("id", "source_url", "is_embedded")
            # Always locked in the same order, so two switches can't deadlock.
            .order_by("id")
        )
        for document in changing:
            before = snapshot(document)
            document.is_embedded = flag
            record(request, AuditEntry.UPDATE, document, before)
        ids = [document.pk for document in changing]
        Document.objects.filter(pk__in=ids).update(is_embedded=flag)
    return ids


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
        documents = Document.objects.filter(source_url=url)
        if not documents.exists():
            raise NotFound("No documents come from that source.")
        ids = switch(request, documents, flag)
        return Response(
            {"source_url": url, "is_embedded": flag, "changed": len(ids), "changed_ids": ids}
        )


class DocumentViewSet(
    ConsoleAPIView,
    AuditedWritesMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Chunks by ?source=, ?q= (words in the text or title) and ?state=
    (excluded or no_vector), at least one of them, and PATCH
    {"is_embedded": true|false} on one chunk. Documents come from
    ingest_site, so there is no create or delete.

    All the chunks of a source are listed; a search stops at LIST_LIMIT.
    """

    LIST_LIMIT = 200

    queryset = Document.objects.defer("embedding").order_by("source_url", "id")
    serializer_class = DocumentSerializer
    # post is only for bulk/.
    http_method_names = ["get", "post", "patch", "head", "options"]

    def list(self, request, *args, **kwargs):
        filters = DocumentFilterSerializer(data=request.query_params.dict())
        filters.is_valid(raise_exception=True)
        q, state, source = (filters.validated_data[k] for k in ("q", "state", "source"))
        # has_vector needs the vector column, so it is read for these rows.
        rows = Document.objects.order_by("source_url", "id")
        if source:
            rows = rows.filter(source_url=source)
        if q:
            rows = rows.filter(Q(chunk__icontains=q) | Q(title__icontains=q))
        if state == "excluded":
            rows = rows.filter(is_embedded=False)
        elif state == "no_vector":
            rows = rows.filter(embedding__isnull=True)
        if q or state:
            rows = rows[: self.LIST_LIMIT]
        return Response(self.get_serializer(rows, many=True).data)

    @action(detail=False, methods=["post"])
    def bulk(self, request):
        """{"ids": [..], "is_embedded": bool}: undoes a source switch, given
        the changed_ids it answered with."""
        data = DocumentSwitchSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        ids, flag = data.validated_data["ids"], data.validated_data["is_embedded"]
        changed = switch(request, Document.objects.filter(pk__in=ids), flag)
        return Response({"changed": len(changed)})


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
