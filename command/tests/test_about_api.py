import io
from datetime import date, timedelta
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework import status

from about.models import Experience, Honour, gd_storage
from base.testing import FakeDrive
from command.models import AuditEntry
from contact.models import Contact

from .helpers import OWNER_EMAIL, ConsoleTestCase, DevConsoleTestCase

EXPERIENCES = "/command/experiences/"
HONOURS = "/command/honours/"
STORED_NAME = "about/banner.png"


def experience_payload(**overrides):
    return {
        "type": "w",
        "start_date": "2024-01-08",
        "end_date": "2024-06-28",
        "institution": "Farpoint",
        "location": "Toronto, ON",
        "about": "Built retrieval services",
        **overrides,
    }


def honour_payload(**overrides):
    return {
        "type": "c",
        "title": "Cloud Practitioner",
        "about": "Cloud fundamentals",
        "issue_date": "2025-03-14",
        "sub_about": "",
        "certification_no": "ABC-123",
        **overrides,
    }


def banner_upload():
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "white").save(buffer, format="PNG")
    return SimpleUploadedFile("banner.png", buffer.getvalue(), content_type="image/png")


def offline_drive():
    """Stand in for Google Drive on the banner field's storage.

    Saving returns a fixed name and the URL is made up. The Drive client
    itself is swapped for an object with no attributes, so any call that
    would reach the network fails the test instead.
    """
    patches = [
        mock.patch.object(gd_storage, "_drive_service", mock.NonCallableMock(spec=[])),
        mock.patch.object(gd_storage, "exists", return_value=False),
        mock.patch.object(gd_storage, "_save", return_value=STORED_NAME),
        mock.patch.object(gd_storage, "url", return_value="https://drive.test/banner.png"),
    ]
    return patches


class AboutWriteTestCase(DevConsoleTestCase):
    """About writes ask the public site to refresh /about. Here that call is
    stubbed to succeed; test_revalidate.py covers the call itself."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch("command.about_api.notify_about_changed", return_value=True)
        self.notify = patcher.start()
        self.addCleanup(patcher.stop)


class ExperienceAPITests(AboutWriteTestCase):
    def test_experience_crud_round_trip(self):
        response = self.client.post(EXPERIENCES, experience_payload(), format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertEqual(AuditEntry.objects.count(), 1)
        created = response.json()
        self.assertIs(created["revalidated"], True)
        self.assertEqual(created["type"], "w")
        pk = created["id"]
        detail = f"{EXPERIENCES}{pk}/"

        response = self.client.get(EXPERIENCES)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        [row] = response.json()
        self.assertEqual(
            set(row),
            {"id", "type", "start_date", "end_date", "institution", "location",
             "about", "created_at"},
        )

        response = self.client.patch(detail, {"about": "Shipped search"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response.json()["about"], "Shipped search")
        self.assertIs(response.json()["revalidated"], True)
        self.assertEqual(AuditEntry.objects.count(), 2)
        update = AuditEntry.objects.get(action="update")
        self.assertEqual(update.before["about"], "Built retrieval services")
        self.assertEqual(update.after["about"], "Shipped search")
        self.assertEqual(update.actor_email, OWNER_EMAIL)
        self.assertEqual(update.model, "about.experience")
        self.assertEqual(update.object_id, str(pk))

        # A 200 with a body rather than a bare 204, so the console can say
        # whether the public page was refreshed.
        response = self.client.delete(detail)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"revalidated": True})
        self.assertEqual(AuditEntry.objects.count(), 3)
        self.assertEqual(self.notify.call_count, 3)
        self.assertFalse(Experience.objects.exists())
        deletion = AuditEntry.objects.get(action="delete")
        self.assertEqual(deletion.object_id, str(pk))
        self.assertEqual(deletion.before["about"], "Shipped search")
        self.assertIsNone(deletion.after)

        creation = AuditEntry.objects.get(action="create")
        self.assertIsNone(creation.before)
        self.assertEqual(creation.after["start_date"], "2024-01-08")

    def test_experience_future_start_date_400(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        response = self.refused(
            "post", EXPERIENCES, status.HTTP_400_BAD_REQUEST,
            data=experience_payload(start_date=tomorrow, end_date=None), format="json",
        )
        self.assertIn("start_date", response.json())
        self.assertFalse(Experience.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())
        self.notify.assert_not_called()

    def test_experience_end_before_start_400(self):
        response = self.refused(
            "post", EXPERIENCES, status.HTTP_400_BAD_REQUEST,
            data=experience_payload(start_date="2020-01-01", end_date="2019-01-01"),
            format="json",
        )
        self.assertIn("end_date", response.json())
        self.assertFalse(Experience.objects.exists())

        pk = self.client.post(
            EXPERIENCES, experience_payload(start_date="2020-01-01", end_date=None),
            format="json",
        ).json()["id"]
        self.notify.reset_mock()
        response = self.refused(
            "patch", f"{EXPERIENCES}{pk}/", status.HTTP_400_BAD_REQUEST,
            data={"end_date": "2019-01-01"}, format="json",
        )
        self.assertIn("end_date", response.json())
        self.assertIsNone(Experience.objects.get(pk=pk).end_date)
        self.assertEqual(AuditEntry.objects.count(), 1)
        self.notify.assert_not_called()

    def test_experience_ongoing_end_date_null_ok(self):
        response = self.client.post(
            EXPERIENCES, experience_payload(end_date=None), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertIsNone(response.json()["end_date"])
        self.assertIsNone(Experience.objects.get().end_date)

    def test_text_over_150_chars_400(self):
        response = self.refused(
            "post", EXPERIENCES, status.HTTP_400_BAD_REQUEST,
            data=experience_payload(about="x" * 151), format="json",
        )
        self.assertIn("about", response.json())
        self.assertFalse(Experience.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())

        response = self.client.post(
            EXPERIENCES, experience_payload(about="x" * 150), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)

    def test_write_rolls_back_when_audit_fails(self):
        # The audit entry shares the write's transaction: if logging fails,
        # the write is undone too.
        existing = Experience.objects.create(**experience_payload())
        detail = f"{EXPERIENCES}{existing.pk}/"
        writes = [
            ("post", EXPERIENCES, {"data": experience_payload(), "format": "json"}),
            ("patch", detail, {"data": {"about": "Changed"}, "format": "json"}),
            ("delete", detail, {}),
        ]
        broken = mock.patch("command.base.record", side_effect=RuntimeError("audit down"))
        for method, url, kwargs in writes:
            with self.subTest(method=method), broken, self.assertLogs("django.request"):
                with self.assertRaises(RuntimeError):
                    getattr(self.client, method)(url, **kwargs)
        self.assertEqual(list(Experience.objects.values_list("pk", "about")),
                         [(existing.pk, "Built retrieval services")])
        self.assertFalse(AuditEntry.objects.exists())
        self.notify.assert_not_called()

    def test_failed_delete_rolls_back_its_audit_entry(self):
        # The audit entry is written before the row is deleted; if the
        # delete then fails, the entry must not survive it.
        existing = Experience.objects.create(**experience_payload())
        broken = mock.patch.object(Experience, "delete", side_effect=RuntimeError("db down"))
        with broken, self.assertLogs("django.request"):
            with self.assertRaises(RuntimeError):
                self.client.delete(f"{EXPERIENCES}{existing.pk}/")
        self.assertTrue(Experience.objects.filter(pk=existing.pk).exists())
        self.assertFalse(AuditEntry.objects.exists())

    def test_unchanged_update_is_not_audited(self):
        existing = Experience.objects.create(**experience_payload())
        response = self.client.patch(
            f"{EXPERIENCES}{existing.pk}/",
            {"about": "Built retrieval services"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertFalse(AuditEntry.objects.exists())
        # Asking the site to refresh an unchanged page is harmless, and
        # simpler than tracking whether anything moved.
        self.assertIs(response.json()["revalidated"], True)

    def test_type_is_the_raw_code(self):
        response = self.refused(
            "post", EXPERIENCES, status.HTTP_400_BAD_REQUEST,
            data=experience_payload(type="work"), format="json",
        )
        self.assertIn("type", response.json())


class HonourAPITests(AboutWriteTestCase):
    def setUp(self):
        super().setUp()
        for patcher in offline_drive():
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_honour_create_requires_banner_400(self):
        response = self.refused(
            "post", HONOURS, status.HTTP_400_BAD_REQUEST,
            data=honour_payload(), format="multipart",
        )
        self.assertIn("banner", response.json())
        self.assertFalse(Honour.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())
        self.notify.assert_not_called()

    def test_honour_create_with_banner_201(self):
        response = self.client.post(
            HONOURS, honour_payload(banner=banner_upload()), format="multipart"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        body = response.json()
        self.assertEqual(body["type"], "c")
        self.assertEqual(
            set(body),
            {"id", "type", "banner", "title", "about", "issue_date", "sub_about",
             "certification_no", "created_at", "revalidated"},
        )
        honour = Honour.objects.get()
        self.assertEqual(honour.banner.name, STORED_NAME)
        gd_storage._save.assert_called_once()
        entry = AuditEntry.objects.get()
        self.assertEqual(entry.action, "create")
        self.assertEqual(entry.model, "about.honour")
        self.assertEqual(entry.after["banner"], STORED_NAME)
        self.assertEqual(entry.after["issue_date"], "2025-03-14")

    def test_honour_future_issue_date_400(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        response = self.refused(
            "post", HONOURS, status.HTTP_400_BAD_REQUEST,
            data=honour_payload(issue_date=tomorrow, banner=banner_upload()),
            format="multipart",
        )
        self.assertIn("issue_date", response.json())
        self.assertFalse(Honour.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())

    def test_honour_title_over_150_chars_400(self):
        response = self.refused(
            "post", HONOURS, status.HTTP_400_BAD_REQUEST,
            data=honour_payload(title="x" * 151, banner=banner_upload()),
            format="multipart",
        )
        self.assertIn("title", response.json())
        self.assertFalse(Honour.objects.exists())

    def test_honour_update_without_new_banner_keeps_it(self):
        honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())
        response = self.client.patch(
            f"{HONOURS}{honour.pk}/", {"title": "Solutions Architect"}, format="multipart"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertIs(response.json()["revalidated"], True)
        honour.refresh_from_db()
        self.assertEqual(honour.title, "Solutions Architect")
        self.assertEqual(honour.banner.name, STORED_NAME)
        entry = AuditEntry.objects.get()
        self.assertEqual(entry.before["title"], "Cloud Practitioner")
        self.assertEqual(entry.after["banner"], STORED_NAME)

    def test_honour_delete_audited_without_drive(self):
        honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())
        response = self.client.delete(f"{HONOURS}{honour.pk}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"revalidated": True})
        self.assertFalse(Honour.objects.exists())
        entry = AuditEntry.objects.get()
        self.assertEqual(entry.action, "delete")
        self.assertEqual(entry.model, "about.honour")
        self.assertEqual(entry.before["banner"], STORED_NAME)
        self.assertIsNone(entry.after)
        # _drive_service has no attributes, so any Drive call would have
        # raised above; the storage helpers were not used either.
        gd_storage._save.assert_not_called()
        gd_storage.exists.assert_not_called()


class HonourLinkTests(AboutWriteTestCase):
    def setUp(self):
        super().setUp()
        self.drive = FakeDrive().install(self, gd_storage)
        for i in range(3):
            Honour.objects.create(banner=f"banner{i}.png", **honour_payload())

    def test_list_asks_drive_once_per_banner(self):
        first = self.client.get(HONOURS).json()
        self.assertEqual(
            {row["banner"] for row in first},
            {f"https://drive.test/banner{i}.png?v=1" for i in range(3)})
        self.assertEqual(len(self.drive.searches), 3)
        self.drive.searches.clear()
        self.assertEqual(self.client.get(HONOURS).json(), first)
        self.assertEqual(self.drive.searches, [])

    def test_public_page_and_console_share_links(self):
        self.client.get("/about/")
        self.drive.searches.clear()
        self.client.get(HONOURS)
        self.assertEqual(self.drive.searches, [])

    def test_a_missing_file_is_null(self):
        self.drive.missing.add("banner0.png")
        banners = [row["banner"] for row in self.client.get(HONOURS).json()]
        self.assertEqual(banners.count(None), 1)


class HonourDriveDownTests(AboutWriteTestCase):
    """Drive answers an error when asked for the banner's URL.

    The row is still there, so the console lists it with no banner rather
    than failing the whole page, and a write that has committed still
    answers 200 and asks the site to refresh.
    """

    def setUp(self):
        super().setUp()
        for patcher in offline_drive():
            patcher.start()
            self.addCleanup(patcher.stop)
        gd_storage.url.side_effect = RuntimeError("drive down")
        self.honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())

    def test_list_and_detail_show_no_banner(self):
        for url in (HONOURS, f"{HONOURS}{self.honour.pk}/"):
            with self.subTest(url=url):
                with self.assertLogs("command.serializers", "WARNING") as logs:
                    response = self.client.get(url)
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                body = response.json()
                row = body[0] if isinstance(body, list) else body
                self.assertIsNone(row["banner"])
                self.assertEqual(row["title"], "Cloud Practitioner")
                [line] = logs.output
                self.assertIn("RuntimeError", line)
                self.assertNotIn("drive down", line)

    def test_patch_still_answers_and_refreshes(self):
        with self.assertLogs("command.serializers", "WARNING"):
            response = self.client.patch(
                f"{HONOURS}{self.honour.pk}/", {"title": "Solutions Architect"},
                format="multipart",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertIsNone(response.json()["banner"])
        self.assertIs(response.json()["revalidated"], True)
        self.assertEqual(AuditEntry.objects.get().action, "update")
        self.notify.assert_called_once_with()

    def test_create_still_takes_the_upload(self):
        with self.assertLogs("command.serializers", "WARNING"):
            response = self.client.post(
                HONOURS, honour_payload(banner=banner_upload()), format="multipart"
            )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertIsNone(response.json()["banner"])
        gd_storage._save.assert_called_once()
        created = Honour.objects.get(pk=response.json()["id"])
        self.assertEqual(created.banner.name, STORED_NAME)
        self.assertEqual(AuditEntry.objects.get().action, "create")
        self.notify.assert_called_once_with()


class RequiresAuthTests(ConsoleTestCase):
    """Production settings and no token: every console route says 401."""

    def test_requires_auth(self):
        experience = Experience.objects.create(**experience_payload())
        honour = Honour.objects.create(banner=STORED_NAME, **honour_payload())
        [contact] = Contact.objects.bulk_create(
            [Contact(name="Ada", email="ada@example.com", message="Hello")]
        )
        routes = [
            ("get", EXPERIENCES),
            ("post", EXPERIENCES),
            ("get", f"{EXPERIENCES}{experience.pk}/"),
            ("put", f"{EXPERIENCES}{experience.pk}/"),
            ("patch", f"{EXPERIENCES}{experience.pk}/"),
            ("delete", f"{EXPERIENCES}{experience.pk}/"),
            ("get", HONOURS),
            ("post", HONOURS),
            ("get", f"{HONOURS}{honour.pk}/"),
            ("put", f"{HONOURS}{honour.pk}/"),
            ("patch", f"{HONOURS}{honour.pk}/"),
            ("delete", f"{HONOURS}{honour.pk}/"),
            ("get", "/command/contacts/"),
            ("get", f"/command/contacts/{contact.pk}/"),
            ("patch", f"/command/contacts/{contact.pk}/"),
            ("delete", f"/command/contacts/{contact.pk}/"),
        ]
        for method, url in routes:
            with self.subTest(method=method, url=url):
                with self.assertLogs(level="WARNING"):
                    response = getattr(self.client, method)(url, HTTP_X_CONSOLE="1")
                self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
                self.assertEqual(list(response.json()), ["detail"])
        self.assertEqual(Experience.objects.count(), 1)
        self.assertEqual(Honour.objects.count(), 1)
        self.assertEqual(Contact.objects.count(), 1)
        self.assertFalse(AuditEntry.objects.exists())
