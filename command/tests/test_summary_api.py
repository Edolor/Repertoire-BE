"""The counts behind the sidebar badges and the Overview page."""
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework import status

from assistant.models import Conversation, Message
from command.models import HealthSample
from contact.models import Contact

from .helpers import ConsoleTestCase, DevConsoleTestCase

SUMMARY = "/command/summary/"


def sample(name, status_, at):
    HealthSample.objects.create(name=name, status=status_, at=at)


class SummaryTests(DevConsoleTestCase):
    def body(self):
        response = self.client.get(SUMMARY)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()

    def test_nothing_stored_yet(self):
        self.assertEqual(
            self.body(),
            {
                "contacts": {"unread": 0, "spam": 0, "bin": 0},
                "answers": {"unreviewed": 0, "bad": 0},
                "health": {"status": "ok", "attention": 0, "checked_at": None},
            },
        )

    def test_a_message_counts_in_one_box_only(self):
        now = timezone.now()
        # bulk_create sends no signal, so nothing is mailed.
        Contact.objects.bulk_create(
            Contact(name="Ada", email="ada@example.com", message="Hello", **fields)
            for fields in (
                {}, {},
                {"read_at": now},
                {"is_spam": True},
                {"is_spam": True, "read_at": now},
                {"deleted_at": now},
                {"deleted_at": now, "is_spam": True},
            )
        )
        self.assertEqual(self.body()["contacts"], {"unread": 2, "spam": 2, "bin": 2})

    def test_answers_to_review_and_bad_ones(self):
        now = timezone.now()
        conversation = Conversation.objects.create()

        def add(role="model", at=now, **fields):
            Message.objects.create(
                conversation=conversation, role=role, content="x", created_at=at, **fields
            )

        add()
        add(at=now - timedelta(days=29))
        add(at=now - timedelta(days=31))
        add(role="user")
        add(blocked_reason="error")
        add(verdict="good")
        add(verdict="bad")
        # A bad answer still needs fixing after a month.
        add(verdict="bad", at=now - timedelta(days=60))
        self.assertEqual(self.body()["answers"], {"unreviewed": 2, "bad": 2})

    def test_health_is_the_worst_of_the_latest_samples(self):
        now = timezone.now()
        hour_ago = now - timedelta(hours=1)
        sample("database", "failing", hour_ago)
        sample("database", "ok", now)
        sample("backup", "ok", hour_ago)
        sample("backup", "warning", now)
        health = self.body()["health"]
        self.assertEqual(health, {"status": "warning", "attention": 1,
                                  "checked_at": now.isoformat()})
        sample("umami", "failing", now)
        health = self.body()["health"]
        self.assertEqual((health["status"], health["attention"]), ("failing", 2))

    @override_settings(HEALTH_PHOENIX_URL="")
    def test_a_check_no_longer_shown_does_not_count(self):
        now = timezone.now()
        sample("phoenix", "failing", now)
        sample("retired", "failing", now)
        sample("database", "ok", now)
        self.assertEqual(self.body()["health"]["status"], "ok")

    def test_never_runs_a_check(self):
        with mock.patch("command.health._run", side_effect=AssertionError("ran a check")):
            self.body()

    def test_query_count_does_not_grow(self):
        now = timezone.now()
        for hours in range(5):
            for name in ("database", "backup", "umami"):
                sample(name, "ok", now - timedelta(hours=hours))
        # The signed-in owner, contacts, answers and health.
        with self.assertNumQueries(4):
            self.client.get(SUMMARY)

    def test_reads_only(self):
        self.refused("post", SUMMARY, status.HTTP_405_METHOD_NOT_ALLOWED)


class SummaryAuthTests(ConsoleTestCase):
    def refused(self, code):
        with self.assertLogs("django.request", "WARNING"):
            response = self.client.get(SUMMARY)
        self.assertEqual(response.status_code, code)

    def test_needs_a_signed_in_owner(self):
        self.refused(status.HTTP_401_UNAUTHORIZED)

    def test_staff_only(self):
        self.owner.is_staff = False
        self.owner.save()
        self.sign_in()
        self.refused(status.HTTP_403_FORBIDDEN)
