"""Calendar days in a time zone, for the pages that show one row a day.

The midnights are worked out here and handed to the database as moments, so
a day on which the clocks change is as long as it really was, and a zone
works even when Postgres does not know its name (browsers still send old
ones, such as Asia/Calcutta)."""
from datetime import date, datetime, time, timedelta, timezone

from django.contrib.postgres.fields import ArrayField
from django.db.models import DateTimeField, F, Func, IntegerField, Value


def last_days(count: int, zone, now: datetime) -> list[date]:
    """The last days in the zone, today included, oldest first."""
    today = now.astimezone(zone).date()
    return [today - timedelta(days=n) for n in reversed(range(count))]


def day_start(day: date, zone) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)


def day_number(field: str, days: list[date], zone) -> Func:
    """Which of the days a time falls on, in SQL: 1 for the first of them,
    0 for anything earlier. The days must be oldest first, and the last one
    has no end."""
    starts = [day_start(day, zone).astimezone(timezone.utc) for day in days]
    return Func(
        F(field),
        Value(starts, output_field=ArrayField(DateTimeField())),
        function="width_bucket",
        output_field=IntegerField(),
    )
