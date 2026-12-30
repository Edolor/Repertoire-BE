"""The summary counts, usage, health and the click heatmap."""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from analytics.heatmap import heatmap, pages
from analytics.models import Click
from analytics.views import clean_path
from assistant.models import Message
from contact.models import Contact

from .base import ConsoleAPIView
from .health import latest_status, run_checks, with_history
from .serializers import TimeZoneFilterSerializer
from .usage import daily_usage


REVIEW_DAYS = 30


class SummaryView(ConsoleAPIView, APIView):
    """What needs the owner's attention, for the sidebar badges and the
    Overview. Every page load asks for it, so it only counts: health is
    the last stored sample, and no check runs."""

    def get(self, request):
        in_bin = Q(deleted_at__isnull=False)
        contacts = Contact.objects.aggregate(
            unread=Count("pk", filter=Q(read_at__isnull=True, is_spam=False) & ~in_bin),
            spam=Count("pk", filter=Q(is_spam=True) & ~in_bin),
            bin=Count("pk", filter=in_bin),
        )
        recent = timezone.now() - timedelta(days=REVIEW_DAYS)
        answers = Message.objects.filter(role="model").aggregate(
            unreviewed=Count("pk", filter=Q(blocked_reason="", verdict="", created_at__gte=recent)),
            # However old: a bad answer stays on the list until it is dealt with.
            bad=Count("pk", filter=Q(verdict=Message.BAD)),
        )
        return Response({"contacts": contacts, "answers": answers, "health": latest_status()})


def _zone(request):
    """The time zone in ?tz=, UTC when there is none."""
    filters = TimeZoneFilterSerializer(data=request.query_params.dict())
    filters.is_valid(raise_exception=True)
    return filters.validated_data["tz"]


class UsageView(ConsoleAPIView, APIView):
    """Chat tokens, estimated cost, refusals and rate-limit hits per day,
    newest first, with today's spend against the daily budget and the
    totals of the same number of days before. ?days= from 1 to 180,
    default 14. The days are those of ?tz=, but the budget's day and the
    rate-limit counts are always UTC."""

    def get(self, request):
        raw = request.query_params.get("days", "14").strip()
        if not raw.isdigit() or not 1 <= int(raw) <= 180:
            raise ValidationError({"days": "Use a whole number from 1 to 180."})
        return Response(daily_usage(int(raw), _zone(request)))


class HealthView(ConsoleAPIView, APIView):
    """Whether the parts that fail quietly are fine: the database, the last
    deploy, the backup, the HTTPS certificates, the click purge, today's
    assistant budget, Phoenix and Umami. Each check is ok, warning or
    failing with one sentence; "status" is the worst of them. Stored samples add
    how long each has been that way, its last 30 days (in ?tz=) and the
    changes."""

    def get(self, request):
        # Checked first, so a wrong zone does not wait for the checks.
        zone = _zone(request) if request.query_params.get("tz") else None
        return Response(with_history(run_checks(), zone=zone))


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
