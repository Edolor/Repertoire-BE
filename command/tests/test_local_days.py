"""Health and Usage by the owner's own days instead of UTC ones."""
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.cache import caches
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework import status

from assistant import ratelimit
from assistant.models import Conversation, Message
from command import health

from .helpers import DevConsoleTestCase
from .test_health_api import HEALTH, own_cache
from .test_health_history import live, sample

USAGE = "/command/usage/"
TORONTO = ZoneInfo("America/Toronto")
HOUR = timedelta(hours=1)


def utc(*when):
    return datetime(*when, tzinfo=dt_timezone.utc)


def toronto(*when):
    return datetime(*when, tzinfo=TORONTO).astimezone(dt_timezone.utc)


def hourly(name, status_, start, end):
    while start < end:
        sample(name, status_, start)
        start += HOUR


class HealthDaysTests(TestCase):
    now = toronto(2026, 12, 30, 12)

    def days(self, zone=TORONTO, check="backup", now=None):
        """{date: status} of the days with something recorded."""
        body = health.with_history(live(**{check: "ok"}), now or self.now, zone)
        days = body["checks"][0]["days"]
        self.assertEqual(len(days), 30)
        self.assertEqual(days, sorted(days, key=lambda d: d["date"]))
        return {d["date"]: d["status"] for d in days if d["status"] != "none"}

    def test_evening_to_morning_marks_both_days(self):
        start, end = toronto(2026, 12, 22, 21, 42), toronto(2026, 12, 23, 6, 42)
        for status_ in ("failing", "warning"):
            health.HealthSample.objects.all().delete()
            hourly("backup", "ok", start - 5 * HOUR, start)
            hourly("backup", status_, start, end)
            hourly("backup", "ok", end, end + 24 * HOUR)
            with self.subTest(status_):
                self.assertEqual(
                    self.days(),
                    {"2026-12-22": status_, "2026-12-23": status_, "2026-12-24": "ok"},
                )
                # On the UTC clock all of it was the 23rd.
                self.assertEqual(
                    self.days(zone=None),
                    {"2026-12-22": "ok", "2026-12-23": status_, "2026-12-24": "ok"},
                )

    def test_a_failure_seen_only_before_midnight_still_reaches_the_new_day(self):
        sample("backup", "failing", toronto(2026, 12, 22, 23, 42))
        sample("backup", "ok", toronto(2026, 12, 23, 0, 42))
        self.assertEqual(self.days(), {"2026-12-22": "failing", "2026-12-23": "failing"})

    def test_a_failure_over_at_midnight_does_not(self):
        sample("backup", "failing", toronto(2026, 12, 22, 23))
        sample("backup", "ok", toronto(2026, 12, 23))
        self.assertEqual(self.days(), {"2026-12-22": "failing", "2026-12-23": "ok"})

    def test_what_is_left_over_never_hides_something_worse(self):
        sample("backup", "warning", toronto(2026, 12, 22, 23, 42))
        sample("backup", "failing", toronto(2026, 12, 23, 0, 42))
        self.assertEqual(self.days(), {"2026-12-22": "warning", "2026-12-23": "failing"})

    def test_a_day_without_samples_stays_not_recorded(self):
        # The hourly job did not run on the 21st and 22nd. The check was last
        # known to fail, but nobody looked.
        sample("backup", "failing", toronto(2026, 12, 20, 12))
        sample("backup", "ok", toronto(2026, 12, 23, 12))
        self.assertEqual(self.days(), {"2026-12-20": "failing", "2026-12-23": "failing"})

    def test_one_check_does_not_mark_another(self):
        sample("umami", "failing", toronto(2026, 12, 22, 23, 42))
        sample("umami", "ok", toronto(2026, 12, 23, 0, 42))
        sample("backup", "ok", toronto(2026, 12, 23, 0, 42))
        self.assertEqual(self.days(), {"2026-12-23": "ok"})

    def test_the_last_day_is_the_owners_today(self):
        # 21:00 on the 29th in Toronto, already the 30th in UTC.
        now = toronto(2026, 12, 29, 21)
        sample("backup", "ok", now)
        self.assertEqual(self.days(now=now), {"2026-12-29": "ok"})
        self.assertEqual(self.days(now=now, zone=None), {"2026-12-30": "ok"})
        self.assertEqual(self.days(now=now, zone=ZoneInfo("Asia/Tokyo")), {"2026-12-30": "ok"})

    def test_the_window_starts_at_the_owners_midnight(self):
        sample("backup", "failing", toronto(2026, 11, 30, 23, 59))
        sample("backup", "ok", toronto(2026, 12, 1))
        self.assertEqual(self.days(), {"2026-12-01": "ok"})

    def test_days_the_clocks_change(self):
        # In 2026 Toronto goes forward on 8 March and back on 1 November.
        for before, month, day, hours, after in (
            ("2026-03-07", 3, 8, 23, "2026-03-09"),
            ("2026-10-31", 11, 1, 25, "2026-11-02"),
        ):
            with self.subTest(month=month):
                health.HealthSample.objects.all().delete()
                start = toronto(2026, month, day)
                self.assertEqual(toronto(2026, month, day + 1) - start, hours * HOUR)
                sample("backup", "ok", start - HOUR / 2)
                sample("backup", "warning", start)
                sample("backup", "warning", start + (hours - 0.5) * HOUR)
                sample("backup", "ok", start + hours * HOUR)
                self.assertEqual(
                    self.days(now=toronto(2026, month, day + 9, 12)),
                    {before: "ok", f"2026-{month:02}-{day:02}": "warning", after: "ok"},
                )

    def test_two_queries_as_without_a_zone(self):
        hourly("backup", "ok", self.now - 60 * HOUR, self.now)
        hourly("backup", "failing", self.now - 200 * HOUR, self.now - 100 * HOUR)
        for zone in (None, TORONTO):
            with self.assertNumQueries(2):
                self.days(zone)


@own_cache
class HealthZoneTests(DevConsoleTestCase):
    def get(self, **params):
        ran = live(backup="ok")
        with mock.patch("command.insights_api.run_checks", return_value=ran) as checks, \
                mock.patch("django.utils.timezone.now", return_value=toronto(2026, 12, 23, 21)):
            response = self.client.get(HEALTH, params)
        return response, checks

    def dates(self, **params):
        response, _ = self.get(**params)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return [d["date"] for d in response.json()["checks"][0]["days"]
                if d["status"] == "failing"]

    def test_days_follow_the_given_time_zone(self):
        sample("backup", "failing", toronto(2026, 12, 22, 21, 42))
        sample("backup", "ok", toronto(2026, 12, 23, 6, 42))
        self.assertEqual(self.dates(tz="America/Toronto"), ["2026-12-22", "2026-12-23"])
        for params in ({}, {"tz": ""}):
            self.assertEqual(self.dates(**params), ["2026-12-23"])

    def test_unknown_time_zone_is_400_and_runs_no_check(self):
        for name in ("Mars/Base", "America", "../etc/passwd", "x" * 400, "a\x00"):
            with self.subTest(name[:20]), self.assertLogs("django.request", "WARNING"):
                response, checks = self.get(tz=name)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("tz", response.json())
                checks.assert_not_called()

    def test_a_name_only_browsers_still_use(self):
        # Postgres does not know this one.
        sample("backup", "failing", utc(2026, 12, 22, 19))
        self.assertEqual(self.dates(tz="Asia/Calcutta"), ["2026-12-23"])


@override_settings(ASSISTANT_RETENTION_DAYS=180)
class UsageDaysTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        caches["assistant_budget"].clear()
        self.conversation = Conversation.objects.create()

    def at(self, now):
        """Make it this moment for the usage page and the counters."""
        for name in ("command.usage.datetime", "assistant.ratelimit.datetime"):
            patcher = mock.patch(name, wraps=datetime)
            patcher.start().now.return_value = now
            self.addCleanup(patcher.stop)
        # The cache too, or a count saved at this moment has already expired
        # by the real clock.
        for name, value in (
            ("assistant.ratelimit.time.time", now.timestamp()),
            ("django.core.cache.backends.db.tz_now", now.astimezone(dt_timezone.utc)),
        ):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, *moments):
        Message.objects.bulk_create(
            Message(conversation=self.conversation, role="user", content="q", created_at=at)
            for at in moments
        )

    def usage(self, days, **params):
        response = self.client.get(USAGE, {"days": days, **params})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return response.json()

    def questions(self, days, **params):
        return [(d["date"], d["questions"]) for d in self.usage(days, **params)["days"]]

    def test_an_evening_belongs_to_the_owners_day(self):
        self.at(toronto(2026, 12, 29, 21))
        self.ask(toronto(2026, 12, 28, 23, 59), toronto(2026, 12, 29), toronto(2026, 12, 29, 20))
        self.assertEqual(self.questions(2, tz="America/Toronto"),
                         [("2026-12-29", 2), ("2026-12-28", 1)])
        for params in ({}, {"tz": ""}, {"tz": "UTC"}):
            self.assertEqual(self.questions(2, **params), [("2026-12-30", 1), ("2026-12-29", 2)])
        self.assertEqual(self.questions(1, tz="Asia/Calcutta"), [("2026-12-30", 1)])

    def test_the_budget_and_rate_limits_stay_on_utc_days(self):
        self.at(toronto(2026, 12, 29, 12))
        ratelimit.add_spend(900)
        ratelimit.note_rate_limited()
        # Past midnight UTC, still the 29th for the owner.
        self.at(toronto(2026, 12, 29, 21))
        ratelimit.add_spend(50)
        local, plain = self.usage(1, tz="America/Toronto"), self.usage(1)
        self.assertEqual((local["spent_today"], plain["spent_today"]), (50, 50))
        self.assertEqual(local["days"][0]["date"], "2026-12-29")
        self.assertEqual(local["days"][0]["rate_limited"], 1)

    def test_days_the_clocks_change(self):
        for month, day, hours in ((3, 8, 23), (11, 1, 25)):
            with self.subTest(month=month):
                Message.objects.all().delete()
                start = toronto(2026, month, day)
                self.at(start + 40 * HOUR)
                self.ask(start - HOUR / 2, *(start + (n + 0.5) * HOUR for n in range(hours + 2)))
                self.assertEqual([n for _, n in self.questions(3, tz="America/Toronto")],
                                 [2, hours, 1])

    def test_the_period_before_ends_where_the_first_day_starts(self):
        # The clocks go back on 1 November, inside the period before.
        self.at(toronto(2026, 11, 3, 12))
        start, end = toronto(2026, 10, 31), toronto(2026, 11, 2)
        self.ask(start - HOUR / 2, start, end - HOUR / 2, end)
        body = self.usage(2, tz="America/Toronto")
        self.assertEqual(body["previous"]["questions"], 2)
        self.assertEqual([d["questions"] for d in body["days"]], [0, 1])

    def test_costs_the_same_queries_with_and_without_a_zone(self):
        self.ask(*(datetime.now(dt_timezone.utc) - n * 24 * HOUR for n in range(60)))

        def queries(days, **params):
            with CaptureQueriesContext(connection) as captured:
                self.usage(days, **params)
            return len(captured)

        plain = queries(1)
        self.assertEqual(queries(1, tz="America/Toronto"), plain)
        self.assertEqual(queries(80, tz="America/Toronto"), plain)

    def test_unknown_time_zone_is_400(self):
        for name in ("Mars/Base", "America", "../etc/passwd", "x" * 400, "a\x00"):
            with self.subTest(name[:20]):
                body = self.refused("get", USAGE, status.HTTP_400_BAD_REQUEST, data={"tz": name})
                self.assertIn("tz", body.json())
