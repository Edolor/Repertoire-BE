"""Writes that race another request on the same row.

A request loads its row before the write's transaction opens, so by the
time it saves, another request may have changed the row. These tests hand
the view such an out-of-date copy (by patching get_object) and check the
write and its audit entry go by the row as it is in the database.
"""
import threading
import time
from unittest import mock

from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITransactionTestCase

from about.models import Experience, Honour
from command import about_api, contact_api
from command.models import AuditEntry
from contact.models import Contact

from .helpers import dev_settings, make_owner
from .test_about_api import (
    EXPERIENCES,
    HONOURS,
    STORED_NAME,
    AboutWriteTestCase,
    experience_payload,
    honour_payload,
    offline_drive,
)
from .test_contact_api import CONTACTS, make_contacts


def stale_copy(instance, **changed):
    """Load a copy of the row, then change the row behind its back."""
    copy = type(instance).objects.get(pk=instance.pk)
    type(instance).objects.filter(pk=instance.pk).update(**changed)
    return copy


def locked_rows(queries, table):
    return [
        q["sql"] for q in queries
        if "FOR UPDATE" in q["sql"] and f'"{table}"' in q["sql"]
    ]


class StaleUpdateTests(AboutWriteTestCase):
    def setUp(self):
        super().setUp()
        for patcher in offline_drive():
            patcher.start()
            self.addCleanup(patcher.stop)

    def patch_stale(self, viewset, url, copy, data, fmt="json"):
        with mock.patch.object(viewset, "get_object", return_value=copy):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.patch(url, data, format=fmt)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return response, queries

    def test_contact_unread_audited_against_the_locked_row(self):
        # The row was marked read after this request loaded it. Marking it
        # unread changes the database, so it must be logged.
        older, _ = make_contacts()
        copy = stale_copy(older, read_at=timezone.now())
        response, queries = self.patch_stale(
            contact_api.ContactViewSet, f"{CONTACTS}{older.pk}/", copy, {"read": False}
        )
        self.assertFalse(response.json()["read"])
        older.refresh_from_db()
        self.assertIsNone(older.read_at)
        entry = AuditEntry.objects.get()
        self.assertIsNotNone(entry.before["read_at"])
        self.assertIsNone(entry.after["read_at"])
        self.assertTrue(locked_rows(queries.captured_queries, "contact_contact"))

    def test_experience_update_audited_against_the_locked_row(self):
        existing = Experience.objects.create(**experience_payload())
        copy = stale_copy(existing, about="Changed elsewhere")
        response, queries = self.patch_stale(
            about_api.ExperienceViewSet, f"{EXPERIENCES}{existing.pk}/", copy,
            {"about": "Built retrieval services"},
        )
        self.assertEqual(response.json()["about"], "Built retrieval services")
        entry = AuditEntry.objects.get()
        self.assertEqual(entry.before["about"], "Changed elsewhere")
        self.assertEqual(entry.after["about"], "Built retrieval services")
        self.assertTrue(locked_rows(queries.captured_queries, "about_experience"))

    def test_honour_update_audited_against_the_locked_row(self):
        honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())
        copy = stale_copy(honour, title="Changed elsewhere")
        response, queries = self.patch_stale(
            about_api.HonourViewSet, f"{HONOURS}{honour.pk}/", copy,
            {"title": "Cloud Practitioner"}, fmt="multipart",
        )
        self.assertEqual(response.json()["title"], "Cloud Practitioner")
        entry = AuditEntry.objects.get()
        self.assertEqual(entry.before["title"], "Changed elsewhere")
        self.assertEqual(entry.after["title"], "Cloud Practitioner")
        self.assertTrue(locked_rows(queries.captured_queries, "about_honour"))

    def test_update_saves_only_what_was_sent(self):
        # Fields the request did not touch keep the value now in the
        # database, not the one in the stale copy.
        existing = Experience.objects.create(**experience_payload())
        copy = stale_copy(existing, location="Oshawa, ON")
        self.patch_stale(
            about_api.ExperienceViewSet, f"{EXPERIENCES}{existing.pk}/", copy,
            {"about": "Shipped search"},
        )
        existing.refresh_from_db()
        self.assertEqual((existing.about, existing.location),
                         ("Shipped search", "Oshawa, ON"))


class VanishedRowTests(AboutWriteTestCase):
    """The row was deleted by another request after this one loaded it."""

    def setUp(self):
        super().setUp()
        for patcher in offline_drive():
            patcher.start()
            self.addCleanup(patcher.stop)

    def rows(self):
        older, _ = make_contacts()
        return [
            (contact_api.ContactViewSet, CONTACTS, older),
            (about_api.ExperienceViewSet, EXPERIENCES,
             Experience.objects.create(**experience_payload())),
            (about_api.HonourViewSet, HONOURS,
             Honour.objects.create(banner=STORED_NAME, **honour_payload())),
        ]

    def test_delete_of_a_vanished_row_404_and_not_audited(self):
        for viewset, base, instance in self.rows():
            with self.subTest(model=instance._meta.label_lower):
                copy = type(instance).objects.get(pk=instance.pk)
                type(instance).objects.filter(pk=instance.pk).delete()
                with mock.patch.object(viewset, "get_object", return_value=copy):
                    response = self.refused(
                        "delete", f"{base}{instance.pk}/", status.HTTP_404_NOT_FOUND
                    )
                self.assertEqual(list(response.json()), ["detail"])
        self.assertFalse(AuditEntry.objects.exists())
        self.notify.assert_not_called()

    def test_update_of_a_vanished_row_404_and_not_audited(self):
        data = {
            contact_api.ContactViewSet: {"read": True},
            about_api.ExperienceViewSet: {"about": "Shipped search"},
            about_api.HonourViewSet: {"title": "Solutions Architect"},
        }
        for viewset, base, instance in self.rows():
            with self.subTest(model=instance._meta.label_lower):
                copy = type(instance).objects.get(pk=instance.pk)
                type(instance).objects.filter(pk=instance.pk).delete()
                with mock.patch.object(viewset, "get_object", return_value=copy):
                    self.refused(
                        "patch", f"{base}{instance.pk}/", status.HTTP_404_NOT_FOUND,
                        data=data[viewset], format="json",
                    )
                self.assertFalse(type(instance).objects.filter(pk=instance.pk).exists())
        self.assertFalse(AuditEntry.objects.exists())
        self.notify.assert_not_called()


@dev_settings
class RowLockTests(APITransactionTestCase):
    """Two real connections on the same row.

    The test holds a row lock, starts a console request in a thread, waits
    until Postgres reports that request waiting on a lock, changes the row,
    then lets it go. Nothing here depends on timing beyond that wait.
    """

    def setUp(self):
        make_owner()

    def send_while_locked(self, method, url, change, data=None):
        result = {}

        def run():
            try:
                client = APIClient()
                client.credentials(HTTP_X_CONSOLE="1")
                result["response"] = getattr(client, method)(url, data, format="json")
            finally:
                connection.close()

        worker = threading.Thread(target=run)
        with transaction.atomic():
            row = Contact.objects.select_for_update().get(pk=self.contact.pk)
            worker.start()
            self.wait_for_lock_wait()
            change(row)
        worker.join(10)
        self.assertFalse(worker.is_alive(), "the console request never finished")
        return result["response"]

    def wait_for_lock_wait(self):
        deadline = time.monotonic() + 10
        with connection.cursor() as cursor:
            while time.monotonic() < deadline:
                # Only waits in this test database count: the Postgres server
                # may be shared. A row-lock wait sits on the holder's
                # transaction id, which has no database, so join on the
                # backend instead, and clear the activity snapshot each time
                # because Postgres otherwise freezes it for the transaction.
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute(
                    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
                    " WHERE NOT l.granted AND a.datname = current_database()"
                )
                if cursor.fetchone()[0]:
                    return
                time.sleep(0.02)
        self.fail("the console request never waited on the row lock")

    def make_contact(self):
        [self.contact] = Contact.objects.bulk_create(
            [Contact(name="Ada", email="ada@example.com", message="Hello")]
        )
        return f"{CONTACTS}{self.contact.pk}/"

    def test_unread_racing_a_read_leaves_log_and_row_agreeing(self):
        url = self.make_contact()

        def mark_read(row):
            row.read_at = timezone.now()
            row.save(update_fields=["read_at"])

        response = self.send_while_locked("patch", url, mark_read, {"read": False})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.contact.refresh_from_db()
        self.assertIsNone(self.contact.read_at)
        last = AuditEntry.objects.order_by("-at").first()
        self.assertIsNotNone(last, "the change to unread was not logged")
        self.assertIsNotNone(last.before["read_at"])
        self.assertIsNone(last.after["read_at"])

    def test_second_of_two_deletes_404_and_not_audited(self):
        url = self.make_contact()

        def delete_first(row):
            # Stands in for the first DELETE, holding the lock until it commits.
            row.delete()

        with self.assertLogs("django.request", "WARNING"):
            response = self.send_while_locked("delete", url, delete_first)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())
