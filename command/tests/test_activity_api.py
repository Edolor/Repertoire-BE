"""The Activity page: the audit log made readable, and undoing from it."""
import json
import threading
import uuid
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient, APITransactionTestCase

from about.models import Experience, Honour
from assistant.models import Conversation, Document, Message
from command.models import AuditEntry, IngestRun
from contact.models import Contact

from .helpers import OWNER_EMAIL, ConsoleTestCase, DevConsoleTestCase, dev_settings, make_owner
from .test_about_api import (
    EXPERIENCES,
    HONOURS,
    STORED_NAME,
    AboutWriteTestCase,
    experience_payload,
    honour_payload,
    offline_drive,
)
from .test_concurrent_writes import locked_rows
from .test_contact_api import CONTACTS

AUDIT = "/command/audit/"


def entry(model="about.experience", object_id="1", action="update", before=None, after=None, **more):
    return AuditEntry.objects.create(
        actor_email=OWNER_EMAIL, model=model, object_id=str(object_id), action=action,
        before=before, after=after, **more)


def make_document(**fields):
    fields.setdefault("source_url", "https://www.aghoghomena.com/projects/thesis")
    fields.setdefault("content_hash", uuid.uuid4().hex)
    return Document.objects.create(title="Thesis", chunk="Some text", **fields)


class ActivityTestCase(AboutWriteTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("command.activity_api.notify_about_changed", return_value=True)
        self.refresh = patcher.start()
        self.addCleanup(patcher.stop)
        for patcher in offline_drive():
            patcher.start()
            self.addCleanup(patcher.stop)

    def page(self, query=""):
        response = self.client.get(f"{AUDIT}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(set(response.json()), {"results", "next"})
        return response.json()

    def restore(self, pk):
        response = self.client.post(f"{AUDIT}{pk}/restore/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class ListTests(ActivityTestCase):
    def test_nothing_yet(self):
        self.assertEqual(self.page(), {"results": [], "next": None})

    def test_an_edit_reads_as_what_changed(self):
        experience = Experience.objects.create(
            **experience_payload(institution="Ontario Tech University", end_date=None))
        self.client.patch(f"{EXPERIENCES}{experience.pk}/",
                          {"end_date": "2026-12-31", "type": "e"}, format="json")
        [row] = self.page()["results"]
        stored = AuditEntry.objects.get()
        self.assertEqual(
            {k: v for k, v in row.items() if k != "at"},
            {
                "id": str(stored.pk), "actor_email": OWNER_EMAIL, "action": "update",
                "area": "about", "model": "about.experience", "object_id": str(experience.pk),
                "title": "Ontario Tech University",
                "changes": [
                    {"field": "type", "label": "Type", "before": "work", "after": "education"},
                    {"field": "end_date", "label": "End date", "before": None, "after": "2026-12-31"},
                ],
                "can_restore": True, "why_not": "",
            },
        )
        self.assertTrue(row["at"].endswith("Z"))

    def test_create_and_delete_list_the_filled_in_fields(self):
        pk = self.client.post(EXPERIENCES, experience_payload(end_date=None), format="json").json()["id"]
        self.client.delete(f"{EXPERIENCES}{pk}/")
        deleted, created = self.page()["results"]
        for row, side, other in ((created, "after", "before"), (deleted, "before", "after")):
            with self.subTest(action=row["action"]):
                self.assertEqual(
                    {c["field"]: c[side] for c in row["changes"]},
                    {"type": "work", "start_date": "2024-01-08", "institution": "Farpoint",
                     "location": "Toronto, ON", "about": "Built retrieval services"})
                self.assertEqual({c[other] for c in row["changes"]}, {None})
                # In the order of the form, not the order Postgres keeps keys.
                self.assertEqual([c["field"] for c in row["changes"]],
                                 ["type", "start_date", "institution", "location", "about"])
                self.assertEqual(row["title"], "Farpoint")
        self.assertIs(deleted["can_restore"], True)
        self.assertIs(created["can_restore"], False)
        self.assertTrue(created["why_not"])

    def test_honour_title(self):
        honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())
        self.client.delete(f"{HONOURS}{honour.pk}/")
        [row] = self.page()["results"]
        self.assertEqual((row["title"], row["area"]), ("Cloud Practitioner", "about"))

    def test_title_follows_the_new_name(self):
        entry(before={"institution": "Old"}, after={"institution": "New"})
        self.assertEqual(self.page()["results"][0]["title"], "New")

    def test_contact_entries_say_nothing_of_the_visitor(self):
        [contact] = Contact.objects.bulk_create(
            [Contact(name="Ada", email="ada@example.com", message="Hello there")])
        self.client.patch(f"{CONTACTS}{contact.pk}/", {"is_spam": True}, format="json")
        self.client.delete(f"{CONTACTS}{contact.pk}/")
        # Even if an entry ever held more than it should.
        entry("contact.contact", contact.pk, before={"name": "Ada", "message": "Hello there"},
              after={"name": "Ada B", "message": "Hello there you"})
        rows = self.page("?area=contact")["results"]
        self.assertEqual({row["title"] for row in rows}, {"Message"})
        self.assertEqual([[c["field"] for c in row["changes"]] for row in rows],
                         [[], ["deleted_at"], ["is_spam"]])
        self.assertEqual({row["can_restore"] for row in rows}, {False})
        self.assertTrue(all(row["why_not"] for row in rows))
        for text in ("Ada", "ada@example.com", "Hello"):
            self.assertNotIn(text, json.dumps(rows))

    def test_document_entries(self):
        document = make_document()
        self.client.patch(f"/command/documents/{document.pk}/", {"is_embedded": False}, format="json")
        entry("assistant.document", 999999,
              before={"id": 999999, "source_url": "https://gone.example/x", "is_embedded": True},
              after={"id": 999999, "source_url": "https://gone.example/x", "is_embedded": False})
        gone, kept = self.page("?area=documents")["results"]
        self.assertEqual((kept["area"], kept["title"]), ("documents", "Thesis"))
        self.assertEqual(
            [(c["field"], c["before"], c["after"]) for c in kept["changes"]],
            [("is_embedded", True, False)])
        self.assertIs(kept["can_restore"], True)
        # The text is gone, so its address stands in for the title.
        self.assertEqual(gone["title"], "https://gone.example/x")
        self.assertIs(gone["can_restore"], False)
        self.assertTrue(gone["why_not"])

    def test_the_assistants_other_entries_are_listed_but_not_restorable(self):
        entry("command.ingestrun", uuid.uuid4(), "create", after={"status": "running"})
        entry("assistant.message", 4, before={"verdict": ""}, after={"verdict": "bad"})
        review, run = self.page("?area=documents")["results"]
        self.assertEqual((review["title"], run["title"]), ("Answer review", "Re-ingest"))
        self.assertEqual({review["can_restore"], run["can_restore"]}, {False})

    def answer(self, *questions, **fields):
        """An answer to the last of these questions, and its review's entry."""
        conversation = Conversation.objects.create()
        for question in questions:
            Message.objects.create(conversation=conversation, role="user", content=question)
        message = Message.objects.create(
            conversation=conversation, role="model", content="An answer", **fields)
        entry("assistant.message", message.pk, before={"verdict": ""}, after={"verdict": "bad"})
        return message

    def test_an_answer_review_leads_to_its_conversation(self):
        # Without a verdict: it was taken back after this review.
        message = self.answer("Who is Mena?", "And where?")
        Message.objects.create(
            conversation=message.conversation, role="user", content="A later one")
        [row] = self.page("?model=assistant.message")["results"]
        self.assertEqual(row["conversation"], str(message.conversation_id))
        self.assertEqual(row["question"], "And where?")
        # Shown, never stored.
        self.assertNotIn("And where?", json.dumps(AuditEntry.objects.get().after))

    def test_a_long_question_is_cut(self):
        self.answer("word " * 100)
        self.answer("w" * 140)
        exact, long = (row["question"] for row in self.page()["results"])
        self.assertEqual(exact, "w" * 140)
        self.assertEqual(len(long), 140)
        self.assertTrue(long.startswith("word word") and long.endswith("\u2026"))

    def test_a_review_whose_answer_or_question_is_gone(self):
        lone = self.answer()
        self.answer("Who is Mena?").conversation.delete()
        gone, kept = self.page()["results"]
        self.assertEqual((gone["conversation"], gone["question"]), (None, ""))
        self.assertEqual((kept["conversation"], kept["question"]), (str(lone.conversation_id), ""))

    def test_only_answer_reviews_have_a_conversation(self):
        for model in ("about.experience", "contact.contact", "assistant.document"):
            entry(model)
        for row in self.page()["results"]:
            self.assertNotIn("conversation", row)
            self.assertNotIn("question", row)

    def test_filters(self):
        entry(object_id=5)
        entry(object_id=6)
        entry("about.honour", 5)
        entry("contact.contact", uuid.uuid4())
        entry("assistant.document", 5)
        count = lambda query: len(self.page(query)["results"])
        self.assertEqual(count(""), 5)
        self.assertEqual(count("?area=about"), 3)
        self.assertEqual(count("?area=contact"), 1)
        self.assertEqual(count("?area=documents"), 1)
        self.assertEqual(count("?model=about.experience"), 2)
        self.assertEqual(count("?model=about.experience&object_id=5"), 1)
        self.assertEqual(count("?model=about.experience&object_id=77"), 0)
        self.assertEqual(count("?area=contact&model=about.experience"), 0)

    def test_wrong_input_400(self):
        for query, field in (
            ("?area=cookies", "area"), ("?model=account.user", "model"),
            ("?object_id=5", "model"), ("?before=nonsense", "before"),
            (f"?before={uuid.uuid4()}", "before"),
            # Postgres text can't hold a NUL.
            ("?area=%00", "area"), ("?model=%00", "model"), ("?before=%00", "before"),
            ("?model=about.experience&object_id=%00", "object_id"),
        ):
            with self.subTest(query=query):
                self.assertIn(field, self.refused("get", f"{AUDIT}{query}", 400).json())

    def test_pages_cover_every_entry_once(self):
        now = timezone.now()
        # Several share one moment, across the page edge too.
        AuditEntry.objects.bulk_create([
            AuditEntry(actor_email=OWNER_EMAIL, model="about.experience", object_id=str(i),
                       action="update", at=now - timedelta(minutes=i // 10))
            for i in range(120)])
        seen, cursor, sizes = [], "", []
        while True:
            page = self.page(f"?area=about&before={cursor}")
            seen += page["results"]
            sizes.append(len(page["results"]))
            cursor = page["next"]
            if cursor is None:
                break
        self.assertEqual(sizes, [50, 50, 20])
        self.assertEqual(len({row["id"] for row in seen}), 120)
        self.assertEqual([row["at"] for row in seen],
                         sorted((row["at"] for row in seen), reverse=True))

    def test_exactly_one_page_has_no_next(self):
        for i in range(50):
            entry(object_id=i)
        self.assertIsNone(self.page()["next"])

    def test_a_page_costs_the_same_however_full(self):
        for i in range(30):
            document = make_document()
            entry("assistant.document", document.pk, before={"is_embedded": True},
                  after={"is_embedded": False})
        with self.assertNumQueries(3):  # the owner, the entries, their documents
            self.page()

    def test_answer_reviews_cost_one_query_more_however_many(self):
        for count in (1, 30):
            for i in range(count):
                self.answer(f"Question {i}")
            with self.assertNumQueries(3):  # the owner, the entries, their answers
                self.page()


class RestoreTests(ActivityTestCase):
    def test_restore_an_edit(self):
        experience = Experience.objects.create(**experience_payload())
        self.client.patch(f"{EXPERIENCES}{experience.pk}/",
                          {"about": "Oops", "end_date": None}, format="json")
        first = AuditEntry.objects.get()
        body = self.restore(first.pk)
        self.assertEqual(body, {
            "restored": {"model": "about.experience", "object_id": str(experience.pk)},
            "revalidated": True})
        self.refresh.assert_called_once_with()
        experience.refresh_from_db()
        self.assertEqual((experience.about, str(experience.end_date)),
                         ("Built retrieval services", "2024-06-28"))
        # The restore is an edit of its own, so it can be undone as well.
        again = AuditEntry.objects.exclude(pk=first.pk).get()
        self.assertEqual((again.action, again.actor_email), ("update", OWNER_EMAIL))
        self.assertEqual(again.before["about"], "Oops")
        self.assertEqual(again.after, first.before)
        self.restore(again.pk)
        experience.refresh_from_db()
        self.assertEqual(experience.about, "Oops")

    def test_restore_after_later_edits_goes_back_all_the_way(self):
        experience = Experience.objects.create(**experience_payload())
        for text in ("Second", "Third"):
            self.client.patch(f"{EXPERIENCES}{experience.pk}/", {"about": text}, format="json")
        self.restore(AuditEntry.objects.order_by("at").first().pk)
        experience.refresh_from_db()
        self.assertEqual(experience.about, "Built retrieval services")

    def test_restore_twice_changes_and_logs_nothing_more(self):
        experience = Experience.objects.create(**experience_payload())
        self.client.patch(f"{EXPERIENCES}{experience.pk}/", {"about": "Oops"}, format="json")
        first = AuditEntry.objects.get()
        self.restore(first.pk)
        self.restore(first.pk)
        self.assertEqual(AuditEntry.objects.count(), 2)

    def test_restore_a_deleted_experience_keeps_its_id(self):
        experience = Experience.objects.create(**experience_payload())
        created_at = experience.created_at
        self.client.delete(f"{EXPERIENCES}{experience.pk}/")
        self.restore(AuditEntry.objects.get().pk)
        back = Experience.objects.get()
        self.assertEqual(back.pk, experience.pk)
        self.assertEqual((back.institution, back.created_at), ("Farpoint", created_at))
        self.assertEqual(str(back.start_date), "2024-01-08")
        latest = AuditEntry.objects.latest("at")
        self.assertEqual((latest.action, latest.before), ("create", None))
        self.assertEqual(latest.after["id"], experience.pk)

    def test_next_insert_works_even_if_the_sequence_was_behind(self):
        # After a database is rebuilt from a dump, the sequence starts from
        # the rows that were in it, below the id of one deleted earlier.
        entry("about.experience", 5000, "delete",
              before={"id": 5000, **experience_payload(), "created_at": "2024-01-01T00:00:00+00:00"})
        self.restore(AuditEntry.objects.get().pk)
        self.assertEqual(Experience.objects.get().pk, 5000)
        self.assertGreater(Experience.objects.create(**experience_payload()).pk, 5000)

    def test_sequence_never_goes_back(self):
        old = Experience.objects.create(**experience_payload())
        newest = Experience.objects.create(**experience_payload())
        self.client.delete(f"{EXPERIENCES}{old.pk}/")
        self.restore(AuditEntry.objects.get().pk)
        self.assertGreater(Experience.objects.create(**experience_payload()).pk, newest.pk)

    def test_restore_a_deleted_honour_with_its_banner(self):
        honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())
        self.client.delete(f"{HONOURS}{honour.pk}/")
        self.restore(AuditEntry.objects.get().pk)
        back = Honour.objects.get()
        self.assertEqual((back.pk, back.banner.name, back.title),
                         (honour.pk, STORED_NAME, "Cloud Practitioner"))

    def test_an_edit_of_a_row_deleted_since_brings_it_back(self):
        experience = Experience.objects.create(**experience_payload())
        self.client.patch(f"{EXPERIENCES}{experience.pk}/", {"about": "Edited"}, format="json")
        Experience.objects.all().delete()
        self.restore(AuditEntry.objects.get().pk)
        back = Experience.objects.get()
        self.assertEqual((back.pk, back.about), (experience.pk, "Built retrieval services"))

    def test_a_field_the_model_no_longer_has_is_passed_over(self):
        experience = Experience.objects.create(**experience_payload())
        old = entry(object_id=experience.pk, before={"about": "Then", "dropped_field": "x"}, after={})
        self.restore(old.pk)
        experience.refresh_from_db()
        # And what the entry never held stays as it is.
        self.assertEqual((experience.about, experience.institution), ("Then", "Farpoint"))

    def test_restore_a_document_switch(self):
        document = make_document()
        self.client.patch(f"/command/documents/{document.pk}/", {"is_embedded": False}, format="json")
        body = self.restore(AuditEntry.objects.get().pk)
        self.assertEqual(body["restored"], {"model": "assistant.document", "object_id": str(document.pk)})
        # /about does not show documents.
        self.assertIs(body["revalidated"], False)
        self.refresh.assert_not_called()
        document.refresh_from_db()
        self.assertTrue(document.is_embedded)
        self.assertEqual(document.chunk, "Some text")
        self.assertEqual(AuditEntry.objects.count(), 2)

    def test_site_not_refreshed_is_reported(self):
        self.refresh.return_value = False
        experience = Experience.objects.create(**experience_payload())
        self.client.delete(f"{EXPERIENCES}{experience.pk}/")
        self.assertIs(self.restore(AuditEntry.objects.get().pk)["revalidated"], False)

    def test_what_cannot_be_restored_409_in_the_same_words_as_the_list(self):
        run = IngestRun.objects.create(started_by=OWNER_EMAIL, status="failed")
        entries = [
            entry("contact.contact", uuid.uuid4(), "delete", before={"read_at": None}),
            entry("about.experience", 1, "create", after=experience_payload()),
            entry("assistant.document", 999999, before={"is_embedded": True}, after={}),
            entry("command.ingestrun", run.pk, "create", after={}),
            entry("assistant.message", 1, before={"verdict": ""}, after={"verdict": "bad"}),
        ]
        listed = {row["id"]: row["why_not"] for row in self.page()["results"]}
        for item in entries:
            with self.subTest(model=item.model):
                response = self.refused("post", f"{AUDIT}{item.pk}/restore/", 409)
                self.assertEqual(response.json(), {"detail": listed[str(item.pk)]})
        self.assertEqual(AuditEntry.objects.count(), len(entries))
        self.assertFalse(Experience.objects.exists())
        self.refresh.assert_not_called()

    def test_unknown_entry_404(self):
        self.refused("post", f"{AUDIT}{uuid.uuid4()}/restore/", 404)

    def test_rolls_back_when_audit_fails(self):
        experience = Experience.objects.create(**experience_payload())
        old = entry(object_id=experience.pk, before={"about": "Then"}, after={})
        with mock.patch("command.activity_api.record", side_effect=RuntimeError("audit down")):
            with self.assertLogs("django.request"), self.assertRaises(RuntimeError):
                self.client.post(f"{AUDIT}{old.pk}/restore/")
        experience.refresh_from_db()
        self.assertEqual(experience.about, "Built retrieval services")
        self.refresh.assert_not_called()

    def test_row_is_locked(self):
        experience = Experience.objects.create(**experience_payload())
        old = entry(object_id=experience.pk, before={"about": "Then"}, after={})
        with CaptureQueriesContext(connection) as queries:
            self.restore(old.pk)
        self.assertTrue(locked_rows(queries.captured_queries, "about_experience"))


class AccessTests(DevConsoleTestCase):
    def test_restore_needs_the_console_header(self):
        experience = Experience.objects.create(**experience_payload())
        old = entry(object_id=experience.pk, before={"about": "Then"}, after={})
        self.without_console_header()
        self.refused("post", f"{AUDIT}{old.pk}/restore/", 403)
        experience.refresh_from_db()
        self.assertEqual(experience.about, "Built retrieval services")

    def test_the_log_cannot_be_written_to(self):
        for method in ("post", "put", "patch", "delete"):
            self.refused(method, AUDIT, 405)


class SignedOutTests(ConsoleTestCase):
    def test_requires_auth(self):
        old = entry()
        for method, path in (("get", AUDIT), ("post", f"{AUDIT}{old.pk}/restore/")):
            with self.subTest(path=path), self.assertLogs(level="WARNING"):
                response = getattr(self.client, method)(path, HTTP_X_CONSOLE="1")
            self.assertEqual(response.status_code, 401)


@dev_settings
class RestoreRaceTests(APITransactionTestCase):
    """Real connections restoring one deleted row at the same moment."""

    def test_two_restores_at_once_bring_back_one_row(self):
        make_owner()
        old = entry("about.experience", 41, "delete",
                    before={"id": 41, **experience_payload(), "created_at": "2024-01-01T00:00:00+00:00"})
        ready = threading.Barrier(4)
        codes = []

        def run():
            try:
                client = APIClient()
                client.credentials(HTTP_X_CONSOLE="1")
                ready.wait(10)
                codes.append(client.post(f"{AUDIT}{old.pk}/restore/").status_code)
            finally:
                connection.close()

        with mock.patch("command.activity_api.notify_about_changed", return_value=True):
            workers = [threading.Thread(target=run) for _ in range(4)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(15)
        self.assertEqual(codes, [200] * 4)
        self.assertEqual(Experience.objects.get().pk, 41)
        self.assertEqual(AuditEntry.objects.filter(action="create").count(), 1)
        self.assertGreater(Experience.objects.create(**experience_payload()).pk, 41)
