"""Usage, health and the click heatmap."""
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from analytics.heatmap import heatmap, pages
from analytics.models import Click
from analytics.views import clean_path

from .base import ConsoleAPIView
from .health import run_checks
from .usage import daily_usage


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
