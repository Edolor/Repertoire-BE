"""Finding chunks across sources, undoing a switch, and what an ingest run
says it changed."""
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status

from assistant.models import Document
from command import ingest
from command.documents_api import DocumentViewSet
from command.models import AuditEntry, IngestRun

from .helpers import OWNER_EMAIL, ConsoleTestCase, DevConsoleTestCase
from .test_assistant_ops_api import CV, DOCUMENTS, PAGE, RUNS, SOURCES, make_documents

BULK = f"{DOCUMENTS}bulk/"


def chunk(text, title="Notes", **fields):
    return Document.objects.create(
        source_url=fields.pop("source_url", PAGE), title=title, chunk=text,
        content_hash=f"{title}/{text}", **fields,
    )


class DocumentSearchTests(DevConsoleTestCase):
    def ids(self, **params):
        response = self.client.get(DOCUMENTS, params)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return [r["id"] for r in response.json()]

    def test_search_reads_text_and_title_across_sources(self):
        page = chunk("The Inlet helpdesk")
        cv = chunk("Built a helpdesk", title="Resume", source_url=CV)
        titled = chunk("Something else", title="Inlet")
        # By source address, then in the order they were stored.
        self.assertEqual(self.ids(q="HELPDESK"), [cv.pk, page.pk])
        self.assertEqual(self.ids(q="inlet"), [page.pk, titled.pk])
        self.assertEqual(self.ids(q="nothing"), [])

    def test_wildcards_and_quotes_are_plain_text(self):
        percent, _, under, _ = [
            chunk(t) for t in ("100% done", "100 done", "a_b it's", "aXb its")
        ]
        self.assertEqual(self.ids(q="100%"), [percent.pk])
        self.assertEqual(self.ids(q="a_b"), [under.pk])
        self.assertEqual(self.ids(q="it's"), [under.pk])

    def test_state_filters(self):
        docs = make_documents()
        docs[3].is_embedded = False
        docs[3].save()
        self.assertEqual(self.ids(state="excluded"), [docs[3].pk, docs[2].pk])
        self.assertEqual(self.ids(state="no_vector"), [docs[2].pk])
        self.assertEqual(self.ids(state="excluded", source=PAGE), [docs[2].pk])
        self.assertEqual(self.ids(state="excluded", q="chunk 3"), [docs[3].pk])

    def test_search_stops_at_the_limit_and_a_source_does_not(self):
        for i in range(3):
            chunk(f"part {i}")
        with mock.patch.object(DocumentViewSet, "LIST_LIMIT", 2):
            self.assertEqual(len(self.ids(q="part")), 2)
            self.assertEqual(len(self.ids(source=PAGE)), 3)
        self.assertEqual(DocumentViewSet.LIST_LIMIT, 200)

    def test_wrong_input_is_400(self):
        for params in ({}, {"q": "  "}, {"state": "broken"}, {"q": "a\x00"},
                       {"source": "a\x00"}):
            with self.subTest(params):
                response = self.client.get(DOCUMENTS, params)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class UndoTests(DevConsoleTestCase):
    def bulk(self, ids, flag):
        return self.client.post(BULK, {"ids": ids, "is_embedded": flag}, format="json")

    def test_undo_puts_back_only_what_the_switch_changed(self):
        docs = make_documents()  # docs[2] was already excluded
        response = self.client.post(SOURCES, {"source_url": PAGE, "is_embedded": False},
                                    format="json")
        changed = response.json()["changed_ids"]
        self.assertEqual(changed, [docs[0].pk, docs[1].pk])

        response = self.bulk(changed, True)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.json(), {"changed": 2})
        self.assertEqual(
            list(Document.objects.filter(source_url=PAGE).order_by("id")
                 .values_list("is_embedded", flat=True)),
            [True, True, False],
        )
        entry = AuditEntry.objects.first()
        self.assertEqual(AuditEntry.objects.count(), 4)
        self.assertEqual((entry.actor_email, entry.model), (OWNER_EMAIL, "assistant.document"))
        self.assertEqual((entry.before["is_embedded"], entry.after["is_embedded"]), (False, True))

    def test_switch_that_changes_nothing_has_no_ids(self):
        make_documents()
        response = self.client.post(SOURCES, {"source_url": CV, "is_embedded": True},
                                    format="json")
        self.assertEqual(response.json()["changed_ids"], [])

    def test_unknown_repeated_and_already_right_ids_do_not_count(self):
        docs = make_documents()
        response = self.bulk(
            [docs[0].pk, docs[0].pk, docs[2].pk, 999_999_999, 10**30], False
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.json(), {"changed": 1})
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_rows_are_locked_in_id_order(self):
        # Two switches over the same chunks wait for each other instead of
        # deadlocking, and the second sees what the first one left.
        docs = make_documents()
        with CaptureQueriesContext(connection) as queries:
            self.bulk([docs[1].pk, docs[0].pk], False)
        [lock] = [q["sql"] for q in queries.captured_queries if "FOR UPDATE" in q["sql"]]
        self.assertIn('ORDER BY "assistant_document"."id" ASC FOR UPDATE', lock)

    def test_no_ids_changes_nothing(self):
        make_documents()
        self.assertEqual(self.bulk([], False).json(), {"changed": 0})

    def test_wrong_input_is_400(self):
        doc = make_documents()[0]
        for data in ({}, {"ids": [doc.pk]}, {"is_embedded": False},
                     {"ids": doc.pk, "is_embedded": False},
                     {"ids": ["x"], "is_embedded": False},
                     {"ids": [doc.pk], "is_embedded": "perhaps"}):
            with self.subTest(data):
                response = self.client.post(BULK, data, format="json")
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        doc.refresh_from_db()
        self.assertTrue(doc.is_embedded)

    def test_bulk_only_takes_post(self):
        self.refused("get", BULK, status.HTTP_405_METHOD_NOT_ALLOWED)


class CurationAccessTests(ConsoleTestCase):
    def test_bulk_needs_the_owner_and_the_header(self):
        doc = make_documents()[0]
        data = {"ids": [doc.pk], "is_embedded": False}
        signed_out = self.client.post(BULK, data, format="json", HTTP_X_CONSOLE="1")
        self.assertIn(signed_out.status_code, (401, 403))
        self.sign_in()
        self.assertEqual(self.client.post(BULK, data, format="json").status_code, 403)
        doc.refresh_from_db()
        self.assertTrue(doc.is_embedded)


CHANGES = {
    "sources": [{"url": PAGE, "title": "Inlet", "added": 2, "removed": 1, "excluded_lost": 1}],
    "added": 2, "removed": 1, "unchanged": 7,
}


class IngestChangesTests(DevConsoleTestCase):
    def start(self, body, command):
        with mock.patch.object(ingest, "launch", side_effect=ingest.run), \
                mock.patch.object(ingest, "call_command", side_effect=command):
            response = self.client.post(RUNS, body, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        return self.client.get(RUNS).json()[0]

    def test_a_run_keeps_what_the_command_says_it_changed(self):
        def command(name, *args, changes, **options):
            changes.update(CHANGES)

        for dry_run in (True, False):
            row = self.start({"dry_run": dry_run}, command)
            self.assertEqual((row["dry_run"], row["changes"]), (dry_run, CHANGES))

    def test_a_failed_run_has_none(self):
        def command(name, *args, **options):
            raise RuntimeError("sitemap answered 503")

        row = self.start({}, command)
        self.assertEqual((row["status"], row["changes"]), ("failed", {}))

    def test_older_rows_have_none(self):
        IngestRun.objects.create(started_by=OWNER_EMAIL, status=IngestRun.SUCCEEDED)
        self.assertEqual(self.client.get(RUNS).json()[0]["changes"], {})

    def test_changes_cannot_be_sent_in(self):
        row = self.start({"changes": CHANGES}, lambda name, *args, **options: None)
        self.assertEqual(row["changes"], {})
