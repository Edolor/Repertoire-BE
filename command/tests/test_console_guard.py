"""Guards that apply to every console route: the console header on writes,
and the sign-in and staff checks on every view."""
from django.urls import URLPattern, URLResolver
from rest_framework import status
from rest_framework.permissions import IsAdminUser
from rest_framework.views import APIView

from about.models import Experience, Honour, gd_storage
from command import urls as command_urls
from command.authentication import CloudflareAccessAuthentication
from command.models import AuditEntry
from command.views import ConsoleAPIView, ConsoleHeaderRequired
from contact.models import Contact

from .helpers import DevConsoleTestCase
from .test_about_api import (
    EXPERIENCES,
    HONOURS,
    AboutWriteTestCase,
    banner_upload,
    experience_payload,
    honour_payload,
    offline_drive,
)
from .test_contact_api import CONTACTS, make_contacts


class ConsoleHeaderTests(AboutWriteTestCase):
    def assertMissingHeader(self, method, url, **kwargs):
        response = self.refused(method, url, status.HTTP_403_FORBIDDEN, **kwargs)
        self.assertEqual(response.json(), {"detail": "missing console header"})

    def test_json_write_without_header_403(self):
        self.without_console_header()
        self.assertMissingHeader(
            "post", EXPERIENCES, data=experience_payload(), format="json"
        )
        self.assertFalse(Experience.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())

    def test_json_write_with_header_201(self):
        response = self.client.post(EXPERIENCES, experience_payload(), format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_wrong_header_value_403(self):
        self.client.credentials(HTTP_X_CONSOLE="yes")
        self.assertMissingHeader(
            "post", EXPERIENCES, data=experience_payload(), format="json"
        )
        self.assertFalse(Experience.objects.exists())

    def test_multipart_honour_without_header_403(self):
        patchers = offline_drive()
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.without_console_header()
        self.assertMissingHeader(
            "post", HONOURS,
            data=honour_payload(banner=banner_upload()), format="multipart",
        )
        self.assertFalse(Honour.objects.exists())
        self.assertFalse(AuditEntry.objects.exists())
        gd_storage._save.assert_not_called()

        self.client.credentials(HTTP_X_CONSOLE="1")
        response = self.client.post(
            HONOURS, honour_payload(banner=banner_upload()), format="multipart"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_contact_writes_without_header_403(self):
        older, _ = make_contacts()
        detail = f"{CONTACTS}{older.pk}/"
        self.without_console_header()
        self.assertMissingHeader("patch", detail, data={"read": True}, format="json")
        self.assertMissingHeader("delete", detail)
        older.refresh_from_db()
        self.assertIsNone(older.read_at)
        self.assertEqual(Contact.objects.count(), 2)
        self.assertFalse(AuditEntry.objects.exists())

    def test_cors_preflight_does_not_allow_the_header(self):
        # The public site is a CORS origin. Its scripts still can't send
        # X-Console, so they can't write through the owner's cookie.
        response = self.client.options(
            EXPERIENCES,
            HTTP_ORIGIN="https://www.aghoghomena.com",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="x-console",
        )
        # The preflight was answered as a CORS one, with a header list.
        self.assertEqual(
            response.get("Access-Control-Allow-Origin"), "https://www.aghoghomena.com"
        )
        allowed = response["Access-Control-Allow-Headers"].lower()
        self.assertIn("content-type", allowed)
        self.assertNotIn("x-console", allowed)

    def test_reads_need_no_header(self):
        self.without_console_header()
        for url in ("/command/whoami/", EXPERIENCES, HONOURS, CONTACTS):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.head(EXPERIENCES).status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.options(EXPERIENCES).status_code, status.HTTP_200_OK)


def console_views(patterns):
    """Every view class reachable from the given urlpatterns."""
    for entry in patterns:
        if isinstance(entry, URLResolver):
            yield from console_views(entry.url_patterns)
        elif isinstance(entry, URLPattern):
            yield entry.callback.cls


def guard_problems(view):
    problems = []
    if list(view.authentication_classes) != [CloudflareAccessAuthentication]:
        problems.append("not signed in through Cloudflare Access")
    if IsAdminUser not in view.permission_classes:
        problems.append("no staff check")
    if ConsoleHeaderRequired not in view.permission_classes:
        problems.append("no console header check")
    return problems


class RouteGuardTests(DevConsoleTestCase):
    def test_every_console_route_is_guarded(self):
        views = set(console_views(command_urls.urlpatterns))
        names = {view.__name__ for view in views}
        # Catch a walk that silently finds nothing.
        self.assertTrue(
            {"WhoAmIView", "ExperienceViewSet", "HonourViewSet", "ContactViewSet"} <= names,
            names,
        )
        for view in views:
            with self.subTest(view=view.__name__):
                self.assertEqual(guard_problems(view), [])

    def test_check_catches_bases_in_the_wrong_order(self):
        # APIView's defaults win when it comes first, so this view would
        # be open to anyone.
        class Misordered(APIView, ConsoleAPIView):
            pass

        self.assertEqual(
            guard_problems(Misordered),
            ["not signed in through Cloudflare Access", "no staff check",
             "no console header check"],
        )

    def test_check_catches_a_dropped_header_check(self):
        class NoHeader(ConsoleAPIView, APIView):
            permission_classes = [IsAdminUser]

        self.assertEqual(guard_problems(NoHeader), ["no console header check"])
