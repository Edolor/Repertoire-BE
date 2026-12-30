from rest_framework import status
from rest_framework.test import APITestCase
from django.urls import reverse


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
