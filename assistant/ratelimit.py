"""
Two-tier fixed-window rate limit keyed on the visitor's IP.

IP, not the client-supplied visitorId, because visitorId is trivially
rotated. The IP comes from contact.client_ip, which trusts Cloudflare's
CF-Connecting-IP and never the X-Forwarded-For header a sender can set.
Counts live in the "assistant" cache, a database table shared by every
gunicorn worker.
"""

from __future__ import annotations

import time

from django.conf import settings
from django.core.cache import caches

from contact.client_ip import client_ip as _visitor_ip


def client_ip(request) -> str:
    return _visitor_ip(request) or "unknown"


def _parse(rate: str) -> tuple[int, int]:
    num, period = rate.split("/")
    seconds = {"sec": 1, "min": 60, "hour": 3600, "day": 86400}[period]
    return int(num), seconds


def check(request) -> tuple[bool, int]:
    """Returns (allowed, retry_after_seconds)."""
    cache = caches["assistant"]
    ip = client_ip(request)
    now = int(time.time())
    for rate in (settings.ASSISTANT_RATE_BURST, settings.ASSISTANT_RATE_DAILY):
        limit, window = _parse(rate)
        bucket = now // window
        key = f"asst:rl:{window}:{ip}:{bucket}"
        count = cache.get(key, 0)
        if count >= limit:
            return False, window - (now % window)
        # get-then-set has a benign race under extreme concurrency; for an
        # abuse limit on a portfolio site that slack is acceptable.
        cache.set(key, count + 1, timeout=window)
    return True, 0


# ---- daily token budget kill-switch -------------------------------------

_BUDGET_KEY = "asst:budget:{day}"


def budget_exceeded() -> bool:
    cache = caches["assistant_budget"]
    day = int(time.time()) // 86400
    spent = cache.get(_BUDGET_KEY.format(day=day), 0)
    return spent >= settings.ASSISTANT_DAILY_TOKEN_BUDGET


def add_spend(tokens: int) -> None:
    if not tokens:
        return
    cache = caches["assistant_budget"]
    day = int(time.time()) // 86400
    key = _BUDGET_KEY.format(day=day)
    cache.set(key, cache.get(key, 0) + tokens, timeout=86400)
