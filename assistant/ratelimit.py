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
from datetime import date, datetime, timezone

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
_EPOCH = date(1970, 1, 1)


def _day_number(day=None) -> int:
    """Days since 1970-01-01 (UTC): today, or the given date."""
    if day is None:
        return int(time.time()) // 86400
    return (day - _EPOCH).days


def spent_on(day=None) -> int:
    return caches["assistant_budget"].get(_BUDGET_KEY.format(day=_day_number(day)), 0)


def budget_exceeded() -> bool:
    return spent_on() >= settings.ASSISTANT_DAILY_TOKEN_BUDGET


def add_spend(tokens: int) -> None:
    if not tokens:
        return
    cache = caches["assistant_budget"]
    day = int(time.time()) // 86400
    key = _BUDGET_KEY.format(day=day)
    cache.set(key, cache.get(key, 0) + tokens, timeout=86400)


# ---- rate-limit hits per day, for the console's usage page ---------------

_LIMITED_KEY = "asst:limited:{day}"
# Kept a month. Lives in the budget cache, which holds a few keys a day, so
# the per-IP counters in the "assistant" cache never crowd it out.
_LIMITED_KEEP = 31 * 86400


def note_rate_limited() -> None:
    cache = caches["assistant_budget"]
    key = _LIMITED_KEY.format(day=_day_number())
    cache.set(key, cache.get(key, 0) + 1, timeout=_LIMITED_KEEP)


def rate_limited_on(days) -> dict:
    """{date: hits on that UTC date}. 0 for a day with none, None once the
    count is older than the cache keeps."""
    today = datetime.now(timezone.utc).date()
    keys = {day: _LIMITED_KEY.format(day=_day_number(day)) for day in days
            if (today - day).days * 86400 < _LIMITED_KEEP}
    hits = caches["assistant_budget"].get_many(keys.values())
    return {day: hits.get(keys[day], 0) if day in keys else None for day in days}
