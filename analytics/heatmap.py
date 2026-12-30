"""Heatmap data for the console: clicks binned into BIN-pixel squares."""
from collections import Counter
from datetime import timedelta

from django.db.models import Count, F, Max, Q
from django.db.models.functions import Floor
from django.utils import timezone

from .models import Click

BIN = 8
MAX_BINS = 6000
MAX_TARGETS = 12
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


def _by_target(rows) -> Counter:
    counts = Counter()
    for target, n in rows.order_by("target").values_list("target").annotate(n=Count("id")):
        counts[target or "other"] += n
    return counts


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
    # The total is summed from the same counts, so a click that lands between
    # two queries cannot make the list and the total disagree.
    by_target = _by_target(rows)
    total = by_target.total()
    targets = [{"target": t, "clicks": n} for t, n in by_target.most_common(MAX_TARGETS)]
    elsewhere = total - sum(t["clicks"] for t in targets)
    if elsewhere:
        targets.append({"target": "elsewhere", "clicks": elsewhere})
    return {
        "path": path,
        "device": device,
        "days": days,
        "reference_width": REFERENCE_WIDTH[device],
        "bin": BIN,
        "total": total,
        "max_y": rows.aggregate(m=Max("y"))["m"] or 0,
        "points": points,
        "targets": targets,
    }
