import json
from datetime import timedelta
from unittest import mock

from django.utils import timezone
from rest_framework import status

from command.models import AuditEntry
from contact.models import Contact

from .helpers import OWNER_EMAIL, DevConsoleTestCase

CONTACTS = "/command/contacts/"
# All the audit log may hold about a message.
KEPT = {"id", "created", "read_at", "is_spam", "deleted_at"}


def make_contacts():
    # bulk_create skips post_save, so no reply mail is sent.
    now = timezone.now()
    return Contact.objects.bulk_create([
        Contact(name="Older", email="older@example.com", message="First",
                created=now - timedelta(days=2), ip_address="198.51.100.7"),
        Contact(name="Newer", email="newer@example.com", message="Second",
                created=now - timedelta(hours=1)),
    ])


class ContactAPITests(DevConsoleTestCase):
    def test_contact_list_newest_first_and_read_flag(self):
        older, newer = make_contacts()

        response = self.client.get(CONTACTS)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.json()
        self.assertEqual([row["name"] for row in rows], ["Newer", "Older"])
        self.assertEqual(
            set(rows[0]),
            {"id", "name", "email", "message", "created", "read_at", "is_spam",
             "deleted_at", "read"},
        )
        self.assertFalse(rows[0]["read"])
        self.assertIsNone(rows[0]["read_at"])

        detail = f"{CONTACTS}{older.pk}/"
        response = self.client.get(detail)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["message"], "First")

        response = self.client.patch(detail, {"read": True}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertTrue(response.json()["read"])
        older.refresh_from_db()
        self.assertIsNotNone(older.read_at)
        self.assertIsNotNone(response.json()["read_at"])

        response = self.client.patch(detail, {"read": False}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertFalse(response.json()["read"])
        older.refresh_from_db()
        self.assertIsNone(older.read_at)

        entries = AuditEntry.objects.order_by("at")
        self.assertEqual([e.action for e in entries], ["update", "update"])
        self.assertIsNone(entries[0].before["read_at"])
        self.assertIsNotNone(entries[0].after["read_at"])
        self.assertIsNone(entries[1].after["read_at"])
        self.assertEqual(entries[0].model, "contact.contact")
        self.assertEqual(entries[0].object_id, str(older.pk))

        newer.refresh_from_db()
        self.assertIsNone(newer.read_at)

    def test_marking_read_twice_keeps_first_time(self):
        older, _ = make_contacts()
        detail = f"{CONTACTS}{older.pk}/"
        read_times = []
        for _ in range(2):
            response = self.client.patch(detail, {"read": True}, format="json")
            self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
            older.refresh_from_db()
            read_times.append(older.read_at)
        self.assertIsNotNone(read_times[0])
        self.assertEqual(read_times[1], read_times[0])
        # The second PATCH changed nothing, so only the first is logged.
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_patch_without_read_400(self):
        older, _ = make_contacts()
        response = self.refused(
            "patch", f"{CONTACTS}{older.pk}/", status.HTTP_400_BAD_REQUEST,
            data={"message": "rewritten"}, format="json",
        )
        self.assertIn("read", response.json())
        older.refresh_from_db()
        self.assertEqual(older.message, "First")
        self.assertFalse(AuditEntry.objects.exists())

    def test_patch_cannot_rewrite_the_visitor_fields(self):
        older, _ = make_contacts()
        response = self.client.patch(
            f"{CONTACTS}{older.pk}/",
            {"read": True, "name": "x", "email": "x@example.test", "message": "x"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertTrue(response.json()["read"])
        older.refresh_from_db()
        self.assertEqual(
            (older.name, older.email, older.message),
            ("Older", "older@example.com", "First"),
        )
        self.assertIsNotNone(older.read_at)
        entry = AuditEntry.objects.get()
        self.assertLessEqual(set(entry.after), KEPT)

    def test_contact_delete_audited(self):
        older, newer = make_contacts()
        Contact.objects.filter(pk=older.pk).update(deleted_at=timezone.now())
        response = self.client.delete(f"{CONTACTS}{older.pk}/")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(list(Contact.objects.all()), [newer])
        entry = AuditEntry.objects.get()
        self.assertEqual(entry.action, "delete")
        self.assertEqual(entry.model, "contact.contact")
        self.assertEqual(entry.object_id, str(older.pk))
        self.assertEqual(entry.actor_email, OWNER_EMAIL)
        self.assertEqual(entry.before["id"], str(older.pk))
        self.assertIsNone(entry.after)

    def test_contact_writes_do_not_refresh_the_site(self):
        # Messages never appear on the public site, so there is nothing to
        # refresh.
        older, _ = make_contacts()
        detail = f"{CONTACTS}{older.pk}/"
        with mock.patch("command.about_api.notify_about_changed") as notify:
            response = self.client.patch(detail, {"read": True}, format="json")
            self.assertNotIn("revalidated", response.json())
            response = self.client.delete(detail)
            self.assertNotIn("revalidated", response.json())
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        notify.assert_not_called()

    def test_contact_create_not_allowed_405(self):
        response = self.refused(
            "post", CONTACTS, status.HTTP_405_METHOD_NOT_ALLOWED,
            data={"name": "Ada", "email": "ada@example.com", "message": "Hi"},
            format="json",
        )
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())
        self.assertIn("POST", response.json()["detail"])

    def test_contact_put_not_allowed_405(self):
        older, _ = make_contacts()
        self.refused(
            "put", f"{CONTACTS}{older.pk}/", status.HTTP_405_METHOD_NOT_ALLOWED,
            data={"read": True}, format="json",
        )
        older.refresh_from_db()
        self.assertIsNone(older.read_at)

    def test_contact_audit_keeps_no_visitor_details(self):
        older, _ = make_contacts()
        detail = f"{CONTACTS}{older.pk}/"
        self.client.patch(detail, {"read": True}, format="json")
        self.client.delete(detail)
        self.client.delete(detail)
        entries = list(AuditEntry.objects.all())
        self.assertEqual(sorted(e.action for e in entries), ["delete", "update", "update"])
        for entry in entries:
            for snap in (entry.before, entry.after):
                if snap is not None:
                    self.assertLessEqual(set(snap), KEPT)
        stored = json.dumps([[e.before, e.after] for e in entries])
        for detail_text in ("Older", "older@example.com", "First", "198.51.100.7"):
            with self.subTest(detail=detail_text):
                self.assertNotIn(detail_text, stored)
        # The message itself is gone from the database.
        self.assertFalse(Contact.objects.filter(pk=older.pk).exists())
