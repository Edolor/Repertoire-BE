"""What the Health page says about the past, and the hourly job that
stores it. The checks are replaced here, so nothing leaves the machine."""
import os
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings

from command import health
from command.models import HealthSample

from .test_health_api import own_cache

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=dt_timezone.utc)
LABELS = {check_id: label for check_id, label, *_ in health.CHECKS}


def hours_ago(hours):
    return NOW - timedelta(hours=hours)


def sample(name, status, at):
    return HealthSample.objects.create(name=name, status=status, at=at)


def live(**statuses):
    """A finished run in which these checks answered with these statuses."""
    checks = [
        {"id": name, "label": LABELS[name], "status": status, "detail": "", "checked_at": NOW.isoformat()}
        for name, status in statuses.items()
    ]
    return {"status": "ok", "checked_at": NOW.isoformat(), "checks": checks}


class HistoryTests(TestCase):
    def history(self, **statuses):
        body = health.with_history(live(**statuses), NOW)
        return body, {check["id"]: check for check in body["checks"]}

    def test_no_samples_yet(self):
        body, checks = self.history(backup="ok")
        self.assertEqual(body["changes"], [])
        self.assertIsNone(checks["backup"]["since"])
        days = checks["backup"]["days"]
        self.assertEqual(len(days), 30)
        self.assertEqual((days[0]["date"], days[-1]["date"]), ("2026-12-01", "2026-12-30"))
        self.assertEqual({day["status"] for day in days}, {"none"})

    def test_since_is_the_start_of_the_current_run(self):
        for hours, status in ((5, "failing"), (4, "ok"), (3, "failing"), (2, "failing"), (1, "failing")):
            sample("backup", status, hours_ago(hours))
        sample("umami", "ok", hours_ago(2))
        _, checks = self.history(backup="failing", umami="ok")
        self.assertEqual(checks["backup"]["since"], hours_ago(3).isoformat())
        self.assertEqual(checks["umami"]["since"], hours_ago(2).isoformat())

    def test_since_is_unknown_when_the_samples_do_not_show_the_current_status(self):
        sample("backup", "ok", hours_ago(1))
        _, checks = self.history(backup="failing")
        self.assertIsNone(checks["backup"]["since"])

    def test_a_day_shows_its_worst_status(self):
        day = datetime(2026, 12, 28, tzinfo=dt_timezone.utc)
        sample("backup", "ok", day)
        sample("backup", "failing", day + timedelta(hours=5))
        sample("backup", "warning", day + timedelta(hours=23, minutes=59))
        sample("backup", "warning", day + timedelta(days=1))
        sample("backup", "ok", day + timedelta(days=1, hours=1))
        _, checks = self.history(backup="ok")
        self.assertEqual(
            [d["status"] for d in checks["backup"]["days"][-4:]],
            ["none", "failing", "warning", "none"],
        )

    @override_settings(TIME_ZONE="America/Toronto")
    def test_days_are_utc_days(self):
        sample("backup", "failing", datetime(2026, 12, 29, 0, 30, tzinfo=dt_timezone.utc))
        _, checks = self.history(backup="ok")
        marked = [d["date"] for d in checks["backup"]["days"] if d["status"] != "none"]
        self.assertEqual(marked, ["2026-12-29"])

    def test_days_before_the_window_are_left_out(self):
        sample("backup", "failing", datetime(2026, 11, 30, 23, 59, tzinfo=dt_timezone.utc))
        sample("backup", "ok", datetime(2026, 12, 1, 0, 0, tzinfo=dt_timezone.utc))
        _, checks = self.history(backup="ok")
        self.assertEqual(checks["backup"]["days"][0], {"date": "2026-12-01", "status": "ok"})
        self.assertEqual(len(checks["backup"]["days"]), 30)

    def test_changes_newest_first_with_the_page_label(self):
        sample("backup", "ok", hours_ago(4))
        sample("backup", "ok", hours_ago(3))
        sample("backup", "failing", hours_ago(2))
        sample("umami", "failing", hours_ago(4))
        sample("umami", "warning", hours_ago(1))
        body, _ = self.history(backup="failing", umami="warning")
        self.assertEqual(
            body["changes"],
            [
                {"name": "umami", "label": "Analytics (Umami)", "from": "failing",
                 "to": "warning", "at": hours_ago(1).isoformat()},
                {"name": "backup", "label": "Database backup", "from": "ok",
                 "to": "failing", "at": hours_ago(2).isoformat()},
            ],
        )

    def test_only_the_latest_twenty_changes(self):
        for hours in range(30):
            sample("backup", "ok" if hours % 2 else "failing", hours_ago(hours))
        body, _ = self.history(backup="failing")
        self.assertEqual(len(body["changes"]), 20)
        self.assertEqual(body["changes"][0]["at"], NOW.isoformat())

    def test_changes_of_a_check_no_longer_shown_are_left_out(self):
        sample("phoenix", "ok", hours_ago(2))
        sample("phoenix", "failing", hours_ago(1))
        body, _ = self.history(backup="ok")
        self.assertEqual(body["changes"], [])

    def test_two_queries_however_many_samples(self):
        for hours in range(50):
            for name in ("backup", "umami", "database"):
                sample(name, "ok" if hours % 3 else "warning", hours_ago(hours))
        with self.assertNumQueries(2):
            self.history(backup="ok", umami="ok", database="ok")


def checks_answering(**answers):
    """Swap the page's table for these checks. An exception is raised."""
    def check(answer):
        def run(now):
            if isinstance(answer, Exception):
                raise answer
            return answer
        return run

    table = [
        (check_id, LABELS[check_id], check(answer), check_id == "umami")
        for check_id, answer in answers.items()
    ]
    return mock.patch.object(health, "CHECKS", table)


@own_cache
@mock.patch.dict(os.environ, {"PERSONAL_EMAIL": "owner@example.com"})
class SampleHealthTests(TestCase):
    def setUp(self):
        health.cache.clear()

    def run_job(self, **answers):
        health.cache.clear()
        out = StringIO()
        with checks_answering(**answers):
            call_command("sample_health", stdout=out)
        return out.getvalue()

    def test_stores_one_sample_per_check_at_one_time(self):
        out = self.run_job(backup=("ok", "Fine."), umami=("failing", "Down."))
        rows = HealthSample.objects.order_by("name")
        self.assertEqual(
            [(r.name, r.status, r.detail) for r in rows],
            [("backup", "ok", "Fine."), ("umami", "failing", "Down.")],
        )
        self.assertEqual(rows[0].at, rows[1].at)
        self.assertIn("stored 2 samples", out)

    def test_one_broken_check_does_not_stop_the_others(self):
        with self.assertLogs("command.health", "ERROR"):
            self.run_job(backup=RuntimeError("boom"), umami=("ok", "Up."))
        self.assertEqual(
            dict(HealthSample.objects.values_list("name", "status")),
            {"backup": "failing", "umami": "ok"},
        )

    def test_a_long_detail_is_cut_to_fit(self):
        self.run_job(backup=("failing", "x" * 500), umami=("ok", ""))
        self.assertEqual(len(HealthSample.objects.get(name="backup").detail), 300)

    def test_deletes_samples_older_than_ninety_days(self):
        now = datetime.now(dt_timezone.utc)
        old = sample("backup", "ok", now - timedelta(days=91))
        kept = sample("backup", "ok", now - timedelta(days=89))
        self.run_job(backup=("ok", ""), umami=("ok", ""))
        ids = set(HealthSample.objects.values_list("pk", flat=True))
        self.assertNotIn(old.pk, ids)
        self.assertIn(kept.pk, ids)

    def test_no_mail_unless_switched_on(self):
        self.run_job(backup=("ok", ""), umami=("ok", ""))
        self.run_job(backup=("failing", "Down."), umami=("ok", ""))
        self.assertEqual(mail.outbox, [])

    @override_settings(HEALTH_ALERT_EMAILS=True)
    def test_mails_once_when_a_check_starts_and_stops_failing(self):
        self.run_job(backup=("ok", ""), umami=("ok", ""))
        self.assertEqual(mail.outbox, [])
        for _ in range(2):
            self.run_job(backup=("failing", "Backups have stopped."), umami=("ok", ""))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["owner@example.com"])
        self.assertIn("Database backup", message.body)
        self.assertIn("Backups have stopped.", message.body)
        self.assertNotIn("Umami", message.body)
        self.run_job(backup=("warning", "Late."), umami=("ok", ""))
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(HEALTH_ALERT_EMAILS=True)
    def test_ok_to_warning_is_not_worth_a_mail(self):
        self.run_job(backup=("ok", ""), umami=("ok", ""))
        self.run_job(backup=("warning", "Late."), umami=("ok", ""))
        self.assertEqual(mail.outbox, [])

    @override_settings(HEALTH_ALERT_EMAILS=True)
    def test_the_first_sample_is_not_a_change(self):
        self.run_job(backup=("failing", "Down."), umami=("ok", ""))
        self.assertEqual(mail.outbox, [])

    @override_settings(HEALTH_ALERT_EMAILS=True)
    def test_a_refused_mail_does_not_lose_the_sample(self):
        self.run_job(backup=("ok", ""), umami=("ok", ""))
        with mock.patch("command.management.commands.sample_health.send_mail",
                        side_effect=OSError("refused")), \
                self.assertLogs("command.management.commands.sample_health", "ERROR"):
            self.run_job(backup=("failing", "Down."), umami=("ok", ""))
        self.assertEqual(HealthSample.objects.filter(name="backup").count(), 2)

    @override_settings(HEALTH_ALERT_EMAILS=True)
    def test_no_owner_address_is_logged_not_raised(self):
        self.run_job(backup=("ok", ""), umami=("ok", ""))
        with mock.patch.dict(os.environ, {"PERSONAL_EMAIL": ""}), \
                self.assertLogs("command.management.commands.sample_health", "ERROR"):
            self.run_job(backup=("failing", "Down."), umami=("ok", ""))
        self.assertEqual(mail.outbox, [])
