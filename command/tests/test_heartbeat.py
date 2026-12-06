"""Scheduled jobs record when they last finished well."""
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from analytics.models import Click
from command.models import Heartbeat


class HeartbeatCommandTests(TestCase):
    def test_records_and_updates_the_backup(self):
        out = StringIO()
        call_command("heartbeat", "backup", stdout=out)
        first = Heartbeat.objects.get(name="backup").last_ok_at
        self.assertIn("backup recorded at", out.getvalue())
        call_command("heartbeat", "backup", "--detail", "db_backup.json", stdout=StringIO())
        beat = Heartbeat.objects.get(name="backup")
        self.assertGreaterEqual(beat.last_ok_at, first)
        self.assertEqual(beat.last_detail, "db_backup.json")
        self.assertEqual(Heartbeat.objects.count(), 1)

    def test_refuses_unknown_names(self):
        with self.assertRaises(CommandError):
            call_command("heartbeat", "bakcup", stdout=StringIO(), stderr=StringIO())
        self.assertFalse(Heartbeat.objects.exists())

    def test_database_failure_is_a_command_error(self):
        with mock.patch("command.heartbeat.Heartbeat.objects.update_or_create",
                        side_effect=RuntimeError("db down")):
            with self.assertRaisesMessage(CommandError, "could not record backup: RuntimeError"):
                call_command("heartbeat", "backup", stdout=StringIO())

    def test_purge_clicks_records_itself(self):
        Click.objects.create(path="/", device="desktop", dx=0, y=0,
                             created_at=datetime.now(dt_timezone.utc) - timedelta(days=400))
        call_command("purge_clicks", stdout=StringIO())
        self.assertEqual(Heartbeat.objects.get(name="purge_clicks").last_detail, "deleted 1 click")

    def test_purge_still_succeeds_when_the_heartbeat_cannot_be_saved(self):
        Click.objects.create(path="/", device="desktop", dx=0, y=0,
                             created_at=datetime.now(dt_timezone.utc) - timedelta(days=400))
        with mock.patch("command.heartbeat.Heartbeat.objects.update_or_create",
                        side_effect=RuntimeError("db down")), \
                self.assertLogs("command.heartbeat", "ERROR"):
            call_command("purge_clicks", stdout=StringIO())
        self.assertFalse(Click.objects.exists())
