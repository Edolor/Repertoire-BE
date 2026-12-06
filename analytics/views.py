"""POST /analytics/clicks/: the public site's click recorder.

Body: {"path": "/about", "w": 1440, "clicks": [{"x": 512, "y": 1200, "t": "a"}]}
x is the click's distance from the window's left edge, y from the page's
top, w the window width. Answers 204 whether or not anything is stored, so
the page learns nothing from it.
"""
import json
import math
import re

from django.conf import settings
from django.core.cache import caches
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from contact.client_ip import client_ip

from .models import Click

MAX_CLICKS = 50
MOBILE_BELOW = 768
_TAG = re.compile(r"^[a-z][a-z0-9-]{0,15}$")


def _int(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # json.loads accepts NaN, Infinity and 1e400, which int() cannot take.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    value = int(value)
    return value if low <= value <= high else None


def clean_path(value):
    """A site path without query or fragment, or None."""
    if not isinstance(value, str):
        return None
    path = value.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith("/") or path.startswith("//") or len(path) > 300:
        return None
    if any(c in path for c in "\\\x00\r\n\t "):
        return None
    return path


def _limited(request) -> bool:
    """A fixed window per IP. The count lives in the cache, never the IP."""
    limit, window = settings.ANALYTICS_CLICK_RATE, 3600
    cache = caches["assistant"]
    key = f"clicks:{client_ip(request)}"
    count = cache.get(key, 0)
    if count >= limit:
        return True
    cache.set(key, count + 1, timeout=window)
    return False


@csrf_exempt
@require_POST
def clicks(request):
    # JSON only: a form post is a "simple" request that skips CORS.
    if request.content_type != "application/json":
        return JsonResponse({"error": "unsupported_media_type"}, status=415)
    if not settings.ANALYTICS_CLICKS_ENABLED or _limited(request):
        return HttpResponse(status=204)
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, TypeError, RecursionError):
        return JsonResponse({"error": "bad_json"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "bad_body"}, status=400)

    path = clean_path(body.get("path"))
    width = _int(body.get("w"), 200, 10000)
    items = body.get("clicks")
    if path is None or width is None or not isinstance(items, list):
        return JsonResponse({"error": "bad_body"}, status=400)

    device = Click.MOBILE if width < MOBILE_BELOW else Click.DESKTOP
    rows = []
    for item in items[:MAX_CLICKS]:
        if not isinstance(item, dict):
            continue
        x = _int(item.get("x"), 0, width)
        y = _int(item.get("y"), 0, 200000)
        if x is None or y is None:
            continue
        tag = item.get("t")
        tag = tag.lower() if isinstance(tag, str) and _TAG.match(tag.lower()) else ""
        rows.append(Click(path=path, device=device, dx=x - width // 2, y=y, target=tag))
    if rows:
        Click.objects.bulk_create(rows)
    return HttpResponse(status=204)
