"""Usage, document curation and re-ingest: the rest of the console's
assistant pages."""
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.core.cache import caches
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status

from assistant import ratelimit
from assistant.models import Conversation, Document, Message
from command import ingest
from command.models import AuditEntry, IngestRun

from .helpers import OWNER_EMAIL, DevConsoleTestCase

USAGE = "/command/usage/"
SOURCES = "/command/documents/sources/"
DOCUMENTS = "/command/documents/"
RUNS = "/command/ingest-runs/"

PAGE = "https://aghoghomena.com/work/inlet"
CV = "https://aghoghomena.com/resume.pdf"


def make_documents():
    docs = []
    for i, (url, embedded) in enumerate(
        [(PAGE, True), (PAGE, True), (PAGE, False), (CV, True)]
    ):
        docs.append(
            Document.objects.create(
                source_url=url,
                title="Inlet" if url == PAGE else "Resume",
                chunk=f"chunk {i}",
                content_hash=f"hash-{i}",
                is_embedded=embedded,
                embedding=[0.0] * 768 if i != 2 else None,
            )
        )
    return docs


class UsageTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        caches["assistant_budget"].clear()

    def _turn(self, when, *, reason="", tin=None, tout=None, conv=None):
        conv = conv or Conversation.objects.create(created_at=when)
        Message.objects.create(conversation=conv, role="user", content="q",
                               blocked_reason=reason if tin is None else "",
                               created_at=when)
        if tin is not None:
            Message.objects.create(conversation=conv, role="model", content="a",
                                   blocked_reason=reason, input_tokens=tin,
                                   output_tokens=tout, created_at=when)
        return conv

    @override_settings(ASSISTANT_PRICE_INPUT_PER_MTOK=0.10,
                       ASSISTANT_PRICE_OUTPUT_PER_MTOK=0.40,
                       ASSISTANT_DAILY_TOKEN_BUDGET=1000)
    def test_days_add_up_by_utc_day(self):
        now = datetime.now(dt_timezone.utc)
        yesterday = now - timedelta(days=1)
        self._turn(now, tin=1_000_000, tout=500_000)
        self._turn(now, reason="injection")
        self._turn(yesterday, tin=10, tout=5, reason="error")
        ratelimit.add_spend(400)
        ratelimit.note_rate_limited()
        ratelimit.note_rate_limited()

        response = self.client.get(USAGE, {"days": 3})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        body = response.json()
        self.assertEqual(body["budget"], 1000)
        self.assertEqual(body["spent_today"], 400)
        self.assertFalse(body["paused"])
        self.assertEqual([d["date"] for d in body["days"]],
                         [(now.date() - timedelta(days=i)).isoformat() for i in range(3)])

        today = body["days"][0]
        self.assertEqual(today["conversations"], 2)
        self.assertEqual(today["questions"], 2)
        self.assertEqual(today["answers"], 1)
        self.assertEqual(today["refusals"], 1)
        self.assertEqual(today["input_tokens"], 1_000_000)
        self.assertEqual(today["output_tokens"], 500_000)
        # 1M in at $0.10 plus 0.5M out at $0.40.
        self.assertEqual(today["estimated_cost_usd"], 0.3)
        self.assertEqual(today["rate_limited"], 2)

        self.assertEqual(body["days"][1]["errors"], 1)
        self.assertEqual(body["days"][1]["refusals"], 0)
        self.assertEqual(body["days"][2]["questions"], 0)
        self.assertEqual(body["days"][2]["rate_limited"], 0)

    @override_settings(ASSISTANT_DAILY_TOKEN_BUDGET=100)
    def test_paused_once_the_budget_is_spent(self):
        ratelimit.add_spend(100)
        self.assertTrue(self.client.get(USAGE).json()["paused"])

    def test_old_rate_limit_counts_say_not_kept(self):
        days = self.client.get(USAGE, {"days": 40}).json()["days"]
        self.assertEqual(len(days), 40)
        self.assertEqual(days[0]["rate_limited"], 0)
        self.assertIsNone(days[-1]["rate_limited"])

    def test_rate_limit_counts_land_on_their_own_day(self):
        now = time.time()
        for days_ago, hits in ((0, 1), (2, 3), (30, 2)):
            with mock.patch("assistant.ratelimit.time.time", return_value=now - days_ago * 86400):
                for _ in range(hits):
                    ratelimit.note_rate_limited()
        days = self.client.get(USAGE, {"days": 33}).json()["days"]
        self.assertEqual([d["rate_limited"] for d in days],
                         [1, 0, 3] + [0] * 27 + [2, None, None])

    # Long enough that both periods have one before them to compare with.
    @override_settings(ASSISTANT_RETENTION_DAYS=180)
    def test_a_long_period_costs_the_same_as_a_short_one(self):
        def queries(days):
            with CaptureQueriesContext(connection) as captured:
                self.client.get(USAGE, {"days": days})
            return len(captured)
        self.assertEqual(queries(40), queries(1))

    def test_bad_days_is_400(self):
        for value in ("0", "181", "seven", "-1"):
            response = self.client.get(USAGE, {"days": value})
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, value)

    def test_a_rate_limited_message_is_counted(self):
        with mock.patch("assistant.views.ratelimit.check", return_value=(False, 30)), \
                mock.patch("assistant.views.llm_configured", return_value=True):
            response = self.client.post("/assistant/message/", {"message": "hi"},
                                        format="json")
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(self.client.get(USAGE).json()["days"][0]["rate_limited"], 1)


class DocumentTests(DevConsoleTestCase):
    def test_sources_list_counts_chunks(self):
        make_documents()
        rows = self.client.get(SOURCES).json()
        self.assertEqual(
            [(r["source_url"], r["chunks"], r["embedded"], r["without_vector"]) for r in rows],
            # Sorted by address: .../resume.pdf before .../work/inlet.
            [(CV, 1, 1, 0), (PAGE, 3, 2, 1)],
        )

    def test_switch_a_whole_source_off_and_audit_each_chunk(self):
        make_documents()
        response = self.client.post(SOURCES, {"source_url": PAGE, "is_embedded": False},
                                    format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.json()["changed"], 2)
        self.assertFalse(Document.objects.filter(source_url=PAGE, is_embedded=True).exists())
        self.assertTrue(Document.objects.get(source_url=CV).is_embedded)

        entries = AuditEntry.objects.filter(model="assistant.document")
        self.assertEqual(entries.count(), 2)
        entry = entries.first()
        self.assertEqual(entry.actor_email, OWNER_EMAIL)
        self.assertEqual(entry.before["is_embedded"], True)
        self.assertEqual(entry.after["is_embedded"], False)
        # The log keeps the switch, not the text or the vector.
        self.assertEqual(set(entry.after), {"id", "source_url", "is_embedded"})

    def test_switching_to_the_current_state_changes_nothing(self):
        make_documents()
        response = self.client.post(SOURCES, {"source_url": CV, "is_embedded": True},
                                    format="json")
        self.assertEqual(response.json()["changed"], 0)
        self.assertFalse(AuditEntry.objects.exists())

    def test_unknown_source_is_404_and_bad_body_400(self):
        make_documents()
        response = self.client.post(SOURCES, {"source_url": "https://x.test/", "is_embedded": False},
                                    format="json")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        response = self.client.post(SOURCES, {"source_url": PAGE}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_chunks_of_a_source(self):
        docs = make_documents()
        response = self.client.get(DOCUMENTS, {"source": PAGE})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.json()
        self.assertEqual([r["id"] for r in rows], [d.pk for d in docs[:3]])
        self.assertEqual([r["has_vector"] for r in rows], [True, True, False])
        self.assertNotIn("embedding", rows[0])

    def test_chunk_list_needs_a_source(self):
        response = self.client.get(DOCUMENTS)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_patch_one_chunk_changes_only_the_switch(self):
        doc = make_documents()[0]
        response = self.client.patch(
            f"{DOCUMENTS}{doc.pk}/",
            {"is_embedded": False, "chunk": "rewritten", "source_url": "https://x.test/"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        doc.refresh_from_db()
        self.assertFalse(doc.is_embedded)
        self.assertEqual(doc.chunk, "chunk 0")
        self.assertEqual(doc.source_url, PAGE)
        self.assertEqual(AuditEntry.objects.get().action, AuditEntry.UPDATE)

    def test_no_create_put_or_delete(self):
        doc = make_documents()[0]
        for method, url in (("post", DOCUMENTS), ("put", f"{DOCUMENTS}{doc.pk}/"),
                            ("delete", f"{DOCUMENTS}{doc.pk}/")):
            response = getattr(self.client, method)(url, {}, format="json")
            self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED, method)
        self.assertEqual(Document.objects.count(), 4)


def fake_ingest(name, *args, stdout, stderr, **options):
    assert name == "ingest_site"
    stdout.write("collected 3 chunk(s)\n")
    stdout.write(f"done dry={'--dry-run' in args}\n")


def failing_ingest(name, *args, stdout, stderr, **options):
    stdout.write("collected 0 chunk(s)\n")
    raise RuntimeError("sitemap answered 503")


class IngestRunTests(DevConsoleTestCase):
    def start(self, body=None, command=fake_ingest):
        # The thread is replaced by an inline run, so the test sees the end.
        with mock.patch.object(ingest, "launch", side_effect=ingest.run), \
                mock.patch.object(ingest, "call_command", side_effect=command):
            return self.client.post(RUNS, body or {}, format="json")

    def test_start_runs_and_records_output(self):
        response = self.start()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        run = IngestRun.objects.get()
        self.assertEqual(run.status, IngestRun.SUCCEEDED)
        self.assertEqual(run.started_by, OWNER_EMAIL)
        self.assertIn("collected 3 chunk(s)", run.output)
        self.assertIn("done dry=False", run.output)
        self.assertIsNotNone(run.finished_at)

        entry = AuditEntry.objects.get()
        self.assertEqual((entry.action, entry.model), (AuditEntry.CREATE, "command.ingestrun"))
        self.assertNotIn("output", entry.after)

        listed = self.client.get(RUNS).json()
        self.assertEqual(listed[0]["status"], "succeeded")

    def test_dry_run_passes_the_flag(self):
        self.start({"dry_run": True})
        self.assertIn("done dry=True", IngestRun.objects.get().output)

    def test_a_failure_is_recorded(self):
        self.start(command=failing_ingest)
        run = IngestRun.objects.get()
        self.assertEqual(run.status, IngestRun.FAILED)
        self.assertIn("Failed: sitemap answered 503", run.output)

    def test_only_one_run_at_a_time(self):
        IngestRun.objects.create(started_by=OWNER_EMAIL)
        with mock.patch.object(ingest, "launch") as launch:
            response = self.client.post(RUNS, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        launch.assert_not_called()
        self.assertEqual(IngestRun.objects.count(), 1)
        self.assertEqual(AuditEntry.objects.count(), 0)

    def test_a_stale_run_is_closed_and_a_new_one_starts(self):
        old = IngestRun.objects.create(
            started_by=OWNER_EMAIL, started_at=timezone.now() - timedelta(hours=2)
        )
        response = self.start()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        old.refresh_from_db()
        self.assertEqual(old.status, IngestRun.FAILED)
        self.assertIn("server restarted", old.output)

    def test_output_is_cut_to_its_end(self):
        def noisy(name, *args, stdout, stderr, **options):
            stdout.write("x" * (ingest.OUTPUT_LIMIT + 50) + "END")

        self.start(command=noisy)
        output = IngestRun.objects.get().output
        self.assertEqual(len(output), ingest.OUTPUT_LIMIT)
        self.assertTrue(output.endswith("END"))

    def test_runs_cannot_be_changed_or_deleted(self):
        run = IngestRun.objects.create(started_by=OWNER_EMAIL, status=IngestRun.SUCCEEDED)
        for method in ("patch", "put", "delete"):
            response = getattr(self.client, method)(f"{RUNS}{run.pk}/", {}, format="json")
            self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED, method)
