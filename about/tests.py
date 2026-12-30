import re
from datetime import date, timedelta
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Honour, gd_storage


class AboutTestCase(APITestCase):
    def test_about_list(self):
        response = self.client.get(reverse("about:list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_about_unauth_methods(self):
        data = {}
        response = self.client.post(reverse("about:list"), data)
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        response = self.client.put(reverse("about:list"), data)
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        response = self.client.patch(reverse("about:list"), data)
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        response = self.client.delete(reverse("about:list"))
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)


class AboutDataTestCase(APITestCase):
    def test_future_dates_are_rejected(self):
        from datetime import date, timedelta
        from django.core.exceptions import ValidationError
        from .models import validate_date
        validate_date(date.today())
        with self.assertRaises(ValidationError):
            validate_date(date.today() + timedelta(days=1))

    def test_shape_and_order(self):
        from datetime import date
        from .models import Experience
        Experience.objects.create(type="w", start_date=date(2021, 8, 1), end_date=date(2023, 8, 1),
                                  institution="Old", location="X", about="A")
        Experience.objects.create(type="w", start_date=date(2026, 1, 1), institution="New",
                                  location="Y", about="B")
        Experience.objects.create(type="e", start_date=date(2025, 1, 1), institution="School",
                                  location="Z", about="C")
        body = self.client.get(reverse("about:list")).json()
        self.assertEqual(set(body), {"experiences", "awards", "education", "certifications"})
        self.assertEqual([e["institution"] for e in body["experiences"]], ["New", "Old"])
        self.assertEqual(body["experiences"][0]["type"], "work")
        self.assertIsNone(body["experiences"][0]["end_date"])
        self.assertEqual(len(body["education"]), 1)

    def test_json_only_in_production(self):
        import runpy
        from unittest import mock

        from django.conf import settings
        from django.utils.module_loading import import_string

        from .views import AboutList

        # The settings as production loads them, whatever DEBUG is here.
        with mock.patch.dict("os.environ", {"DEBUG": "false"}):
            live = runpy.run_path(str(settings.BASE_DIR / "base" / "settings.py"))["REST_FRAMEWORK"]
        renderers = [import_string(r) for r in live["DEFAULT_RENDERER_CLASSES"]]
        negotiation = import_string(live["DEFAULT_CONTENT_NEGOTIATION_CLASS"])

        with (
            mock.patch.object(AboutList, "renderer_classes", renderers),
            mock.patch.object(AboutList, "content_negotiation_class", negotiation),
        ):
            for accept in ["text/html", "text/html,application/xhtml+xml,*/*;q=0.8", "application/json"]:
                response = self.client.get(reverse("about:list"), HTTP_ACCEPT=accept)
                self.assertEqual(response.status_code, 200, accept)
                self.assertEqual(response["Content-Type"], "application/json", accept)


class CorsTestCase(APITestCase):
    def test_portfolio_origin_is_allowed(self):
        response = self.client.get(reverse("about:list"), HTTP_ORIGIN="https://www.aghoghomena.com")
        self.assertEqual(response["Access-Control-Allow-Origin"], "https://www.aghoghomena.com")

    def test_other_origins_get_no_cors_header(self):
        response = self.client.get(reverse("about:list"), HTTP_ORIGIN="https://evil.example")
        self.assertNotIn("Access-Control-Allow-Origin", response)

    def test_health(self):
        response = self.client.get(reverse("health"))
        self.assertEqual(response.json(), {"Status": "Ok"})


class FakeDrive:
    """Stands in for the Drive API client and records every search.

    Only the client is replaced, so the storage's own lookup code still
    runs and each search here is one network call in production.
    """

    def __init__(self):
        self.searches = []
        self.missing = set()
        self.version = 1

    def files(self):
        return self

    def list(self, q, fields):
        self.searches.append(q)
        self._q = q
        return self

    def execute(self):
        found = re.match(r"name = '([^']+)'", self._q)
        name = found.group(1) if found else None
        if name is None or name in self.missing:
            return {"files": []}
        return {"files": [{"name": name, "webContentLink": f"https://drive.test/{name}?v={self.version}"}]}


class BannerUrlTestCase(APITestCase):
    def setUp(self):
        self.drive = FakeDrive()
        patcher = mock.patch.object(gd_storage, "_drive_service", self.drive)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add_honours(self, count, start=0):
        for i in range(start, start + count):
            Honour.objects.create(
                type="a" if i % 2 else "c", banner=f"banner{i}.png", title=f"Honour {i}",
                about="A", issue_date=date(2024, 1, 1) + timedelta(days=i))

    def get_about(self):
        response = self.client.get(reverse("about:list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()

    def test_drive_is_asked_once_per_banner_not_once_per_request(self):
        self.add_honours(6)
        first = self.get_about()
        self.assertEqual(len(self.drive.searches), 6)
        self.assertEqual(
            {h["title"]: h["banner"] for h in first["awards"] + first["certifications"]},
            {f"Honour {i}": f"https://drive.test/banner{i}.png?v=1" for i in range(6)})

        self.drive.searches.clear()
        self.assertEqual(self.get_about(), first)
        self.assertEqual(self.drive.searches, [])

    def test_only_a_new_banner_is_looked_up(self):
        self.add_honours(3)
        self.get_about()
        self.drive.searches.clear()
        self.add_honours(1, start=3)
        self.get_about()
        self.assertEqual(self.drive.searches, ["name = 'banner3.png'"])

    def test_query_count_does_not_grow_with_rows(self):
        self.add_honours(2)
        self.get_about()
        with CaptureQueriesContext(connection) as queries:
            self.get_about()
        expected = len(queries)
        self.add_honours(10, start=2)
        self.get_about()
        with self.assertNumQueries(expected):
            self.get_about()

    def test_a_missing_file_is_null_and_asked_for_again(self):
        self.add_honours(1)
        self.drive.missing.add("banner0.png")
        self.assertIsNone(self.get_about()["certifications"][0]["banner"])
        self.drive.missing.clear()
        self.assertEqual(
            self.get_about()["certifications"][0]["banner"], "https://drive.test/banner0.png?v=1")

    def test_a_drive_error_keeps_the_urls_already_found(self):
        self.add_honours(3)
        real = self.drive.execute

        def fail_on_third():
            if len(self.drive.searches) == 3:
                raise RuntimeError("drive down")
            return real()

        with mock.patch.object(self.drive, "execute", fail_on_third):
            with self.assertRaises(RuntimeError):
                self.client.get(reverse("about:list"))
        self.drive.searches.clear()
        self.get_about()
        self.assertEqual(len(self.drive.searches), 1)

    def test_saving_an_honour_refreshes_its_url(self):
        # A file replaced on Drive under the same name gets a new link.
        self.add_honours(1)
        self.get_about()
        self.drive.version = 2
        Honour.objects.get().save()
        self.assertEqual(
            self.get_about()["certifications"][0]["banner"], "https://drive.test/banner0.png?v=2")
