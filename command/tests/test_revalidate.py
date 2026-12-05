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


def site_response(code):
    # A real Response, so the with block runs its own __exit__; close is
    # swapped for a mock so a test can see it was called.
    response = requests.Response()
    response.status_code = code
    response.close = mock.Mock()
    return response


def site_answers(code):
    return mock.patch(
        "command.revalidate.requests.post", return_value=site_response(code)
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
            stream=True,
        )

    def test_body_never_read_and_response_closed(self):
        # The timeout bounds each socket read, not the whole call, so a site
        # trickling its body could hold the write open. Streaming means the
        # body is never read; closing hands the connection back.
        with site_answers(200) as post:
            self.assertIs(notify_about_changed(), True)
        kwargs = post.call_args.kwargs
        self.assertIs(kwargs["stream"], True)
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertEqual(kwargs["timeout"], 3)
        post.return_value.close.assert_called_once_with()

    def test_response_closed_when_site_refuses(self):
        for code in (302, 500):
            with self.subTest(code=code), site_answers(code) as post:
                with self.assertLogs("command.revalidate", "WARNING"):
                    self.assertIs(notify_about_changed(), False)
                post.return_value.close.assert_called_once_with()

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

    def test_secret_with_trailing_newline_is_sent_stripped(self):
        # A secret pasted with a newline would make requests refuse the
        # header outright, and its error message quotes the whole value.
        sent = []

        def send(adapter, request, **kwargs):
            sent.append(request.headers["x-revalidate-secret"])
            response = requests.Response()
            response.status_code = 200
            response.request = request
            response._content = b""
            response._content_consumed = True
            return response

        with override_settings(SITE_REVALIDATE_SECRET="abc\n"), mock.patch(
            "requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send
        ):
            self.assertIs(notify_about_changed(), True)
        self.assertEqual(sent, ["abc"])

    def test_error_message_text_not_logged(self):
        # requests puts the offending header value in an InvalidHeader
        # message, so only the exception's type may reach the log.
        secret = "s3cr3t\nvalue"
        with override_settings(SITE_REVALIDATE_SECRET=secret), mock.patch(
            "requests.adapters.HTTPAdapter.send", autospec=True
        ) as send:
            with self.assertLogs("command.revalidate", "WARNING") as logs:
                self.assertIs(notify_about_changed(), False)
        send.assert_not_called()
        [line] = logs.output
        self.assertIn("InvalidHeader", line)
        self.assertNotIn("s3cr3t", line)
        self.assertNotIn("value", line.split("InvalidHeader", 1)[1])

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
            return site_response(200)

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

    def test_bad_secret_keeps_the_write_and_stays_out_of_the_log(self):
        existing = Experience.objects.create(**experience_payload())
        with override_settings(SITE_REVALIDATE_SECRET="s3cr3t\nvalue"), mock.patch(
            "requests.adapters.HTTPAdapter.send", autospec=True
        ):
            with self.assertLogs("command.revalidate", "WARNING") as logs:
                response = self.client.patch(
                    f"{EXPERIENCES}{existing.pk}/", {"about": "Shipped search"},
                    format="json",
                )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertIs(response.json()["revalidated"], False)
        self.assertNotIn("s3cr3t", "\n".join(logs.output))
