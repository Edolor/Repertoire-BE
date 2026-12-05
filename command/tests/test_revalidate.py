from unittest import mock

import requests
from django.db import connection
from django.test import SimpleTestCase, override_settings
from rest_framework import status

from about.models import Experience
from command.models import AuditEntry
from command.revalidate import notify_about_changed

from .helpers import DevConsoleTestCase
from .test_about_api import EXPERIENCES, experience_payload

SITE_URL = "https://site.test/api/revalidate"
SECRET = "shared-secret"

site_settings = override_settings(
    SITE_REVALIDATE_URL=SITE_URL, SITE_REVALIDATE_SECRET=SECRET
)


def site_answers(code):
    return mock.patch(
        "command.revalidate.requests.post",
        return_value=mock.Mock(status_code=code),
    )


@site_settings
class NotifyAboutChangedTests(SimpleTestCase):
    def test_revalidate_success_true(self):
        with site_answers(200) as post:
            self.assertIs(notify_about_changed(), True)
        post.assert_called_once_with(
            SITE_URL,
            json={"path": "/about"},
            headers={"x-revalidate-secret": SECRET},
            timeout=3,
            allow_redirects=False,
        )

    def test_revalidate_non_2xx_false(self):
        for code in (401, 500, 503):
            with self.subTest(code=code), site_answers(code):
                with self.assertLogs("command.revalidate", "WARNING"):
                    self.assertIs(notify_about_changed(), False)

    def test_revalidate_unset_url_false_no_call(self):
        cases = [
            ({"SITE_REVALIDATE_URL": ""}, "SITE_REVALIDATE_URL unset"),
            ({"SITE_REVALIDATE_SECRET": ""}, "SITE_REVALIDATE_SECRET unset"),
            (
                {"SITE_REVALIDATE_URL": "", "SITE_REVALIDATE_SECRET": ""},
                "SITE_REVALIDATE_URL and SITE_REVALIDATE_SECRET unset",
            ),
        ]
        for unset, message in cases:
            with self.subTest(**unset), override_settings(**unset):
                with site_answers(200) as post:
                    with self.assertLogs("command.revalidate", "WARNING") as logs:
                        self.assertIs(notify_about_changed(), False)
                post.assert_not_called()
                [line] = logs.output
                self.assertIn(message, line)
                self.assertNotIn(SECRET, line)

    def test_one_warning_logged(self):
        failures = {
            "timeout": mock.patch(
                "command.revalidate.requests.post",
                side_effect=requests.Timeout("slow"),
            ),
            "refused": mock.patch(
                "command.revalidate.requests.post",
                side_effect=requests.ConnectionError("refused"),
            ),
            "bad secret": site_answers(401),
        }
        for name, patch in failures.items():
            with self.subTest(name), patch:
                with self.assertLogs("command.revalidate", "WARNING") as logs:
                    self.assertIs(notify_about_changed(), False)
                self.assertEqual(len(logs.records), 1)
                self.assertEqual(logs.records[0].levelname, "WARNING")
                # The shared secret never ends up in the log.
                self.assertNotIn(SECRET, logs.output[0])

    def test_redirect_not_followed(self):
        # Faked below the session, so requests would really follow a redirect
        # (and carry the secret header to the new host) if it were allowed to.
        for code in (301, 308):
            sent = []

            def send(adapter, request, **kwargs):
                sent.append(request)
                response = requests.Response()
                response.status_code = code if len(sent) == 1 else 200
                response.headers["Location"] = "https://elsewhere.test/catch"
                response.url = request.url
                response.request = request
                response._content = b""
                response._content_consumed = True
                return response

            with self.subTest(code=code), mock.patch(
                "requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send
            ):
                with self.assertLogs("command.revalidate", "WARNING") as logs:
                    self.assertIs(notify_about_changed(), False)
                self.assertEqual([r.url for r in sent], [SITE_URL])
                [line] = logs.output
                self.assertIn(str(code), line)
                self.assertNotIn(SECRET, line)

    def test_unexpected_error_still_false(self):
        boom = mock.patch(
            "command.revalidate.requests.post", side_effect=ValueError("bad url")
        )
        with boom, self.assertLogs("command.revalidate", "WARNING") as logs:
            self.assertIs(notify_about_changed(), False)
        self.assertEqual(len(logs.records), 1)


@site_settings
class RevalidateAfterWriteTests(DevConsoleTestCase):
    def test_revalidate_timeout_false_and_write_kept(self):
        existing = Experience.objects.create(**experience_payload())
        timeout = mock.patch(
            "command.revalidate.requests.post", side_effect=requests.Timeout("slow")
        )
        with timeout, self.assertLogs("command.revalidate", "WARNING"):
            response = self.client.patch(
                f"{EXPERIENCES}{existing.pk}/", {"about": "Shipped search"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertIs(response.json()["revalidated"], False)
        existing.refresh_from_db()
        self.assertEqual(existing.about, "Shipped search")
        self.assertEqual(AuditEntry.objects.get().action, "update")

    def test_revalidate_runs_after_the_write_commits(self):
        # By the time the site is asked to refetch, the transaction holding
        # the write and its audit entry has closed.
        calls = []

        def post(*args, **kwargs):
            calls.append((len(connection.savepoint_ids), Experience.objects.get().about))
            return mock.Mock(status_code=200)

        existing = Experience.objects.create(**experience_payload())
        # TestCase wraps each test in a transaction of its own, so compare
        # the savepoint depth with the test's own rather than with zero. Inside
        # the write's atomic block it would be one deeper.
        baseline = len(connection.savepoint_ids)
        with mock.patch("command.revalidate.requests.post", side_effect=post):
            response = self.client.patch(
                f"{EXPERIENCES}{existing.pk}/", {"about": "Shipped search"},
                format="json",
            )
        self.assertIs(response.json()["revalidated"], True)
        self.assertEqual(calls, [(baseline, "Shipped search")])
