"""Heatmap data for the console: clicks binned into BIN-pixel squares."""
from datetime import timedelta

from django.db.models import Count, F, Max, Q
from django.db.models.functions import Floor
from django.utils import timezone

from .models import Click

BIN = 8
MAX_BINS = 6000
# The width the console draws each device at.
REFERENCE_WIDTH = {Click.DESKTOP: 1280, Click.MOBILE: 390}


def pages(days: int):
    since = timezone.now() - timedelta(days=days)
    return list(
        Click.objects.filter(created_at__gte=since)
        .values("path")
        .annotate(
            clicks=Count("id"),
            desktop=Count("id", filter=Q(device=Click.DESKTOP)),
            mobile=Count("id", filter=Q(device=Click.MOBILE)),
        )
        .order_by("-clicks", "path")[:100]
    )


def heatmap(path: str, device: str, days: int) -> dict:
    since = timezone.now() - timedelta(days=days)
    rows = Click.objects.filter(path=path, device=device, created_at__gte=since)
    bins = (
        rows.annotate(bx=Floor(F("dx") / float(BIN)), by=Floor(F("y") / float(BIN)))
        .values("bx", "by")
        .annotate(n=Count("id"))
        .order_by("-n")[:MAX_BINS]
    )
    points = [[int(b["bx"]) * BIN + BIN // 2, int(b["by"]) * BIN + BIN // 2, b["n"]] for b in bins]
    targets = list(
        rows.values("target").annotate(n=Count("id")).order_by("-n")[:8]
    )
    return {
        "path": path,
        "device": device,
        "days": days,
        "reference_width": REFERENCE_WIDTH[device],
        "bin": BIN,
        "total": rows.count(),
        "max_y": rows.aggregate(m=Max("y"))["m"] or 0,
        "points": points,
        "targets": [{"target": t["target"] or "other", "clicks": t["n"]} for t in targets],
    }
