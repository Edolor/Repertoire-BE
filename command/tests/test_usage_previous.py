"""The Usage page's comparison with the same number of days just before."""
from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.cache import caches
from django.test import override_settings
from rest_framework import status

from assistant.models import Conversation, Message

from .helpers import DevConsoleTestCase

USAGE = "/command/usage/"
EMPTY = {
    "questions": 0, "answers": 0, "refusals": 0, "errors": 0,
    "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0,
}


@override_settings(ASSISTANT_RETENTION_DAYS=90)
class PreviousPeriodTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        caches["assistant_budget"].clear()
        self.midnight = datetime.now(dt_timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        self.conversation = Conversation.objects.create()

    def add(self, at, role="model", **fields):
        Message.objects.create(
            conversation=self.conversation, role=role, content="x", created_at=at, **fields
        )

    def previous(self, days):
        response = self.client.get(USAGE, {"days": days})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()["previous"]

    def test_no_messages_is_zeros(self):
        self.assertEqual(self.previous(7), EMPTY)

    @override_settings(ASSISTANT_PRICE_INPUT_PER_MTOK=0.10, ASSISTANT_PRICE_OUTPUT_PER_MTOK=0.40)
    def test_totals_cover_the_days_just_before_and_no_others(self):
        # ?days=2 is today and yesterday, so the period before is the two
        # days that end at yesterday's midnight.
        end = self.midnight - timedelta(days=1)
        start = end - timedelta(days=2)
        self.add(start, role="user")
        self.add(start, input_tokens=1_000_000, output_tokens=500_000)
        self.add(end - timedelta(seconds=1), input_tokens=1_000_000, output_tokens=0)
        self.add(end - timedelta(hours=1), role="user", blocked_reason="injection")
        self.add(end - timedelta(hours=1), blocked_reason="error")
        # Just outside, on either side.
        self.add(start - timedelta(seconds=1), input_tokens=7)
        self.add(end, input_tokens=7)
        self.assertEqual(
            self.previous(2),
            {
                "questions": 2, "answers": 2, "refusals": 1, "errors": 1,
                "input_tokens": 2_000_000, "output_tokens": 500_000,
                "estimated_cost_usd": 0.4,
            },
        )

    def test_unknown_once_retention_has_eaten_into_the_period(self):
        # 45 days and the 45 before them are 90 calendar days.
        self.assertIsNotNone(self.previous(45))
        self.assertIsNone(self.previous(46))
        self.assertIsNone(self.previous(180))

    def test_a_hundred_and_eighty_days_is_the_most(self):
        self.assertEqual(len(self.client.get(USAGE, {"days": 180}).json()["days"]), 180)
        self.refused("get", USAGE + "?days=181", status.HTTP_400_BAD_REQUEST)
