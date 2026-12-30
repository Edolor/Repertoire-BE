"""Daily usage for the console: chat tokens, estimated cost, refusals and
rate-limit hits, by UTC day (the day the token budget resets on).

The daily rows and their cost cover the answers only. `spent_today` also
counts the check and the follow-up rewrite before each answer, and an estimate
for answers that were stopped, blocked or cut off, so it is higher.
"""
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate

from assistant import ratelimit
from assistant.models import Message

from .conversations import NOT_REFUSALS


def _cost(input_tokens: int, output_tokens: int) -> float:
    return round(
        input_tokens * settings.ASSISTANT_PRICE_INPUT_PER_MTOK / 1_000_000
        + output_tokens * settings.ASSISTANT_PRICE_OUTPUT_PER_MTOK / 1_000_000,
        4,
    )


def budget_today() -> dict:
    """Today's token spend against the daily budget, on the UTC day the
    budget resets on. The Usage and Health pages both read it."""
    return {
        "budget": settings.ASSISTANT_DAILY_TOKEN_BUDGET,
        "spent_today": ratelimit.spent_on(datetime.now(dt_timezone.utc).date()),
        "paused": (not settings.ASSISTANT_ENABLED) or ratelimit.budget_exceeded(),
    }


def _counts() -> dict:
    return {
        "questions": Count("id", filter=Q(role="user")),
        "answers": Count("id", filter=Q(role="model", blocked_reason="")),
        "refusals": Count("id", filter=~Q(blocked_reason__in=NOT_REFUSALS)),
        "errors": Count("id", filter=Q(blocked_reason="error")),
        "input_tokens": Sum("input_tokens", default=0),
        "output_tokens": Sum("output_tokens", default=0),
    }


def _previous(start: datetime, days: int) -> dict | None:
    """Totals for the days just before start. None once the purge has
    reached into them: half a period would read as a sudden rise."""
    first = start - timedelta(days=days)
    kept_since = datetime.now(dt_timezone.utc) - timedelta(days=settings.ASSISTANT_RETENTION_DAYS)
    if first < kept_since:
        return None
    totals = Message.objects.filter(created_at__gte=first, created_at__lt=start).aggregate(**_counts())
    return {
        **totals,
        "estimated_cost_usd": _cost(totals["input_tokens"], totals["output_tokens"]),
    }


def daily_usage(days: int) -> dict:
    today = datetime.now(dt_timezone.utc).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, datetime.min.time(), tzinfo=dt_timezone.utc)

    rows = (
        Message.objects.filter(created_at__gte=start)
        .annotate(day=TruncDate("created_at", tzinfo=dt_timezone.utc))
        .values("day")
        .annotate(conversations=Count("conversation", distinct=True), **_counts())
    )
    by_day = {row["day"]: row for row in rows}
    dates = [today - timedelta(days=offset) for offset in range(days)]
    rate_limited = ratelimit.rate_limited_on(dates)

    out = []
    for day in dates:
        row = by_day.get(day, {})
        tin = row.get("input_tokens", 0)
        tout = row.get("output_tokens", 0)
        out.append(
            {
                "date": day.isoformat(),
                "conversations": row.get("conversations", 0),
                "questions": row.get("questions", 0),
                "answers": row.get("answers", 0),
                "refusals": row.get("refusals", 0),
                "errors": row.get("errors", 0),
                "input_tokens": tin,
                "output_tokens": tout,
                "estimated_cost_usd": _cost(tin, tout),
                # None: the counter for that day is no longer kept.
                "rate_limited": rate_limited[day],
            }
        )

    return {
        **budget_today(),
        "prices_per_mtok": {
            "input": settings.ASSISTANT_PRICE_INPUT_PER_MTOK,
            "output": settings.ASSISTANT_PRICE_OUTPUT_PER_MTOK,
        },
        "days": out,
        "previous": _previous(start, days),
    }
