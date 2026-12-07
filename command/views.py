from datetime import date

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from about.models import Experience, Honour
from analytics.heatmap import heatmap, pages
from analytics.models import Click
from analytics.views import clean_path
from assistant.models import Conversation, Document
from contact.models import Contact

from . import ingest
from .audit import record, snapshot
from .authentication import CloudflareAccessAuthentication
from .models import AuditEntry, IngestRun
from .revalidate import notify_about_changed
from .conversations import OUTCOMES, with_summary
from .health import run_checks
from .serializers import (
    ContactSerializer,
    ConversationDetailSerializer,
    ConversationSerializer,
    DocumentSerializer,
    ExperienceSerializer,
    HonourSerializer,
    IngestRunSerializer,
    SourceSwitchSerializer,
)
from .usage import daily_usage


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


def _day(request, name):
    value = request.query_params.get(name, "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError({name: "Use a date like 2026-12-05."})


class ConversationViewSet(ConsoleAPIView, viewsets.ReadOnlyModelViewSet):
    """Visitor conversations with the site assistant, newest first.

    Read only. Filters: ?outcome= (one of OUTCOMES), ?since= and ?until=
    (dates, both ends included). The list stops at LIST_LIMIT rows.
    """

    LIST_LIMIT = 200

    def get_queryset(self):
        return with_summary(Conversation.objects.all()).order_by("-created_at")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ConversationDetailSerializer
        return ConversationSerializer

    def list(self, request, *args, **kwargs):
        rows = self.get_queryset()
        outcome = request.query_params.get("outcome", "").strip()
        if outcome:
            if outcome not in OUTCOMES:
                raise ValidationError({"outcome": f"Use one of: {', '.join(OUTCOMES)}."})
            rows = rows.filter(outcome=outcome)
        since, until = _day(request, "since"), _day(request, "until")
        if since:
            rows = rows.filter(created_at__date__gte=since)
        if until:
            rows = rows.filter(created_at__date__lte=until)
        serializer = self.get_serializer(rows[: self.LIST_LIMIT], many=True)
        return Response(serializer.data)


class UsageView(ConsoleAPIView, APIView):
    """Chat tokens, estimated cost, refusals and rate-limit hits per UTC
    day, newest first, with today's spend against the daily budget.
    ?days= from 1 to 90, default 14."""

    def get(self, request):
        raw = request.query_params.get("days", "14").strip()
        if not raw.isdigit() or not 1 <= int(raw) <= 90:
            raise ValidationError({"days": "Use a whole number from 1 to 90."})
        return Response(daily_usage(int(raw)))


class HealthView(ConsoleAPIView, APIView):
    """Whether the parts that fail quietly are fine: the database, the last
    deploy, the backup, the HTTPS certificates, the click purge, today's
    assistant budget, Phoenix and Umami. Each check is ok, warning or
    failing with one sentence; "status" is the worst of them."""

    def get(self, request):
        return Response(run_checks())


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


def _days(request, default=30):
    raw = request.query_params.get("days", str(default)).strip()
    if not raw.isdigit() or not 1 <= int(raw) <= 365:
        raise ValidationError({"days": "Use a whole number from 1 to 365."})
    return int(raw)


class HeatmapPagesView(ConsoleAPIView, APIView):
    """Pages with clicks in the last ?days= (default 30), most clicked first."""

    def get(self, request):
        return Response(pages(_days(request)))


class HeatmapView(ConsoleAPIView, APIView):
    """Binned clicks for ?path= and ?device= (desktop or mobile)."""

    def get(self, request):
        path = clean_path(request.query_params.get("path", ""))
        if path is None:
            raise ValidationError({"path": "Use a site path such as /about."})
        device = request.query_params.get("device", Click.DESKTOP)
        if device not in (Click.DESKTOP, Click.MOBILE):
            raise ValidationError({"device": "Use desktop or mobile."})
        return Response(heatmap(path, device, _days(request)))
