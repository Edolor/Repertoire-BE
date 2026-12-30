"""The inbox, the spam box and the bin."""
import json
import uuid
from datetime import timedelta
from unittest import mock

from django.utils import timezone
from rest_framework import status

from command import contact_api
from command.models import AuditEntry
from contact.models import Contact

from .helpers import ConsoleTestCase, DevConsoleTestCase
from .test_concurrent_writes import stale_copy
from .test_contact_api import CONTACTS

BULK = f"{CONTACTS}bulk/"


def make_boxes():
    """One message in each box, plus spam that was binned."""
    now = timezone.now()
    rows = Contact.objects.bulk_create([
        Contact(name="Inbox", email="in@example.com", message="Hello", created=now),
        Contact(name="Spam", email="spam@example.com", message="Buy", is_spam=True,
                created=now - timedelta(hours=1)),
        Contact(name="Binned", email="bin@example.com", message="Old", deleted_at=now,
                created=now - timedelta(hours=2)),
        Contact(name="Binned spam", email="both@example.com", message="Buy", is_spam=True,
                deleted_at=now, created=now - timedelta(hours=3)),
    ])
    return {row.name: row for row in rows}


def url(contact, action=""):
    return f"{CONTACTS}{contact.pk}/{action}"


class BoxTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.rows = make_boxes()

    def names(self, query=""):
        response = self.client.get(f"{CONTACTS}{query}")
        self.assertEqual(response.status_code, 200, response.content)
        return [row["name"] for row in response.json()]

    def test_each_box(self):
        self.assertEqual(self.names(), ["Inbox"])
        self.assertEqual(self.names("?box="), ["Inbox"])
        self.assertEqual(self.names("?box=inbox"), ["Inbox"])
        self.assertEqual(self.names("?box=spam"), ["Spam"])
        self.assertEqual(self.names("?box=bin"), ["Binned", "Binned spam"])

    def test_empty_boxes(self):
        Contact.objects.all().delete()
        for box in ("inbox", "spam", "bin"):
            self.assertEqual(self.names(f"?box={box}"), [])

    def test_unknown_box_400(self):
        response = self.refused("get", f"{CONTACTS}?box=trash", 400)
        self.assertIn("box", response.json())

    def test_row_says_which_box(self):
        [row] = self.client.get(f"{CONTACTS}?box=spam").json()
        self.assertIs(row["is_spam"], True)
        self.assertIsNone(row["deleted_at"])

    def test_detail_finds_a_message_in_any_box(self):
        for name, contact in self.rows.items():
            with self.subTest(name=name):
                response = self.client.get(url(contact))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["name"], name)


class PatchTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.rows = make_boxes()

    def test_mark_spam_and_back(self):
        contact = self.rows["Inbox"]
        for flag in (True, False):
            response = self.client.patch(url(contact), {"is_spam": flag}, format="json")
            self.assertEqual(response.status_code, 200, response.content)
            self.assertIs(response.json()["is_spam"], flag)
            contact.refresh_from_db()
            self.assertIs(contact.is_spam, flag)
            # Reading is a separate matter.
            self.assertIsNone(contact.read_at)
        self.assertEqual(
            [(e.before["is_spam"], e.after["is_spam"]) for e in AuditEntry.objects.order_by("at")],
            [(False, True), (True, False)])

    def test_both_at_once_is_one_entry(self):
        contact = self.rows["Inbox"]
        response = self.client.patch(
            url(contact), {"read": True, "is_spam": True}, format="json")
        self.assertTrue(response.json()["read"] and response.json()["is_spam"])
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_wrong_input_400(self):
        contact = self.rows["Inbox"]
        for body in ({}, {"is_spam": None}, {"is_spam": "maybe"}, {"read": None},
                     {"deleted_at": "2026-01-01T00:00:00Z"}, {"is_spam": True, "read": "x"}):
            with self.subTest(body=body):
                self.refused("patch", url(contact), 400, data=body, format="json")
        contact.refresh_from_db()
        self.assertEqual((contact.is_spam, contact.read_at, contact.deleted_at),
                         (False, None, None))
        self.assertFalse(AuditEntry.objects.exists())

    def test_patch_cannot_bin(self):
        contact = self.rows["Inbox"]
        self.client.patch(url(contact), {"read": True, "deleted_at": "2026-01-01T00:00:00Z"},
                          format="json")
        contact.refresh_from_db()
        self.assertIsNone(contact.deleted_at)


class BinTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.rows = make_boxes()

    def test_delete_bins_then_deletes_for_good(self):
        contact = self.rows["Inbox"]
        response = self.client.delete(url(contact))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["name"], "Inbox")
        self.assertIsNotNone(response.json()["deleted_at"])
        contact.refresh_from_db()
        self.assertIsNotNone(contact.deleted_at)

        response = self.client.delete(url(contact))
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Contact.objects.filter(pk=contact.pk).exists())

        binned, deleted = AuditEntry.objects.order_by("at")
        self.assertEqual((binned.action, deleted.action), ("update", "delete"))
        self.assertIsNone(binned.before["deleted_at"])
        self.assertIsNotNone(binned.after["deleted_at"])
        self.assertIsNone(deleted.after)

    def test_double_click_does_not_delete_for_good(self):
        # Both requests loaded the message while it was still in the inbox.
        # The second only ever meant to bin it.
        contact = self.rows["Inbox"]
        since = timezone.now() - timedelta(minutes=1)
        copy = stale_copy(contact, deleted_at=since)
        with mock.patch.object(contact_api.ContactViewSet, "get_object", return_value=copy):
            response = self.client.delete(url(contact))
        self.assertEqual(response.status_code, 200)
        contact.refresh_from_db()
        self.assertEqual(contact.deleted_at, since)
        self.assertFalse(AuditEntry.objects.exists())

    def test_delete_of_a_message_restored_meanwhile_only_bins_it(self):
        contact = self.rows["Binned"]
        copy = stale_copy(contact, deleted_at=None)
        with mock.patch.object(contact_api.ContactViewSet, "get_object", return_value=copy):
            response = self.client.delete(url(contact))
        self.assertEqual(response.status_code, 200)
        contact.refresh_from_db()
        self.assertIsNotNone(contact.deleted_at)

    def test_restore(self):
        for name in ("Binned", "Binned spam"):
            contact = self.rows[name]
            response = self.client.post(url(contact, "restore/"))
            self.assertEqual(response.status_code, 200, response.content)
            self.assertIsNone(response.json()["deleted_at"])
            # Spam goes back to the spam box.
            self.assertIs(response.json()["is_spam"], contact.is_spam)
        self.assertEqual(AuditEntry.objects.filter(action="update").count(), 2)

    def test_restoring_what_is_not_binned_changes_nothing(self):
        response = self.client.post(url(self.rows["Inbox"], "restore/"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AuditEntry.objects.exists())

    def test_restore_of_a_missing_message_404(self):
        for pk in (uuid.uuid4(), "nonsense"):
            self.refused("post", f"{CONTACTS}{pk}/restore/", 404)

    def test_audit_keeps_no_visitor_details(self):
        contact = self.rows["Inbox"]
        self.client.delete(url(contact))
        self.client.post(url(contact, "restore/"))
        self.client.delete(url(contact))
        self.client.delete(url(contact))
        entries = list(AuditEntry.objects.all())
        self.assertEqual(len(entries), 4)
        for entry in entries:
            for snap in filter(None, (entry.before, entry.after)):
                self.assertEqual(
                    set(snap), {"id", "created", "read_at", "is_spam", "deleted_at"})
        stored = json.dumps([[e.before, e.after] for e in entries])
        for text in ("Inbox", "in@example.com", "Hello"):
            self.assertNotIn(text, stored)


class BulkTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.rows = make_boxes()

    def bulk(self, action, *contacts):
        response = self.client.post(
            BULK, {"ids": [str(getattr(c, "pk", c)) for c in contacts], "action": action},
            format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(set(response.json()), {"changed"})
        return response.json()["changed"]

    def test_each_action_reports_only_what_changed(self):
        rows = self.rows
        everything = list(rows.values())
        clean = [str(rows["Inbox"].pk), str(rows["Binned"].pk)]
        loose = [str(rows["Inbox"].pk), str(rows["Spam"].pk)]
        all_four = [str(c.pk) for c in everything]
        # Each step starts from what the one before it left.
        for action, expected in (
            ("read", all_four), ("read", []), ("unread", all_four), ("unread", []),
            ("spam", clean), ("spam", []), ("not_spam", all_four), ("not_spam", []),
            ("bin", loose), ("bin", []), ("restore", all_four), ("restore", []),
        ):
            with self.subTest(action=action, expected=len(expected)):
                before = AuditEntry.objects.count()
                self.assertEqual(self.bulk(action, *everything), expected)
                # One entry per changed row, none for the rest.
                self.assertEqual(AuditEntry.objects.count() - before, len(expected))

    def test_bin_never_deletes_for_good(self):
        self.bulk("bin", *self.rows.values())
        self.bulk("bin", *self.rows.values())
        self.assertEqual(Contact.objects.count(), 4)

    def test_unknown_and_repeated_ids(self):
        inbox = self.rows["Inbox"]
        self.assertEqual(self.bulk("read", uuid.uuid4(), inbox, inbox), [str(inbox.pk)])
        self.assertEqual(self.bulk("read", uuid.uuid4()), [])
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_wrong_input_400(self):
        pk = str(self.rows["Inbox"].pk)
        for body in (
            {}, {"ids": [pk]}, {"action": "read"}, {"ids": [], "action": "read"},
            {"ids": [pk], "action": "delete"}, {"ids": ["nonsense"], "action": "read"},
            {"ids": pk, "action": "read"},
            {"ids": [str(uuid.uuid4()) for _ in range(201)], "action": "read"},
        ):
            with self.subTest(body=str(body)[:60]):
                self.refused("post", BULK, 400, data=body, format="json")
        self.assertFalse(AuditEntry.objects.exists())

    def test_200_ids_are_fine(self):
        self.assertEqual(self.bulk("read", *[uuid.uuid4() for _ in range(200)]), [])

    def test_all_or_nothing(self):
        real = contact_api.record
        calls = []

        def fail_on_second(*args):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("audit down")
            return real(*args)

        with mock.patch.object(contact_api, "record", side_effect=fail_on_second):
            with self.assertLogs("django.request"), self.assertRaises(RuntimeError):
                self.client.post(BULK, {
                    "ids": [str(c.pk) for c in self.rows.values()], "action": "read",
                }, format="json")
        self.assertEqual(len(calls), 2)
        self.assertFalse(Contact.objects.filter(read_at__isnull=False).exists())
        self.assertFalse(AuditEntry.objects.exists())

    def test_writes_need_the_console_header(self):
        self.without_console_header()
        contact = self.rows["Inbox"]
        for method, path in (("post", BULK), ("post", url(contact, "restore/")),
                             ("delete", url(contact))):
            with self.subTest(path=path):
                self.refused(method, path, 403, data={}, format="json")
        self.assertEqual(Contact.objects.count(), 4)

    def test_get_not_allowed(self):
        self.refused("get", url(self.rows["Inbox"], "restore/"), 405)


class SignedOutTests(ConsoleTestCase):
    def test_requires_auth(self):
        contact = make_boxes()["Inbox"]
        for path in (BULK, url(contact, "restore/")):
            with self.subTest(path=path), self.assertLogs(level="WARNING"):
                response = self.client.post(path, HTTP_X_CONSOLE="1")
            self.assertEqual(response.status_code, 401)
