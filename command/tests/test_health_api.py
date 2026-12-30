"""The Health page's checks: each one's thresholds, and the endpoint's shape
and guards. Time, sockets and HTTP are mocked; nothing leaves the machine."""
import json
import socket
import ssl
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

import requests
from django.core.cache import caches
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework import status

from assistant import ratelimit
from command import health
from command.models import Heartbeat

from .helpers import ConsoleTestCase, DevConsoleTestCase

HEALTH = "/command/health/"
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=dt_timezone.utc)

# The checks cache into the default cache. Tests get their own, so they never
# see (or leave) results in the file cache a local server shares.
own_cache = override_settings(CACHES={
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "health-tests"},
    "assistant": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "health-a"},
    "assistant_budget": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "health-b"},
})


def beat_at(name, when, detail=""):
    Heartbeat.objects.create(name=name, last_ok_at=when, last_detail=detail)


class BackupCheckTests(TestCase):
    def test_never_ran_is_a_warning(self):
        self.assertEqual(health.check_backup(NOW), ("warning", "The backup has not run yet."))

    def test_fresh_backup_is_ok(self):
        beat_at("backup", NOW - timedelta(hours=3))
        self.assertEqual(health.check_backup(NOW), ("ok", "Last uploaded 3 hours ago."))

    def test_thresholds(self):
        cases = [
            (timedelta(hours=26), "ok"),
            (timedelta(hours=26, minutes=1), "warning"),
            (timedelta(hours=50), "warning"),
            (timedelta(hours=50, minutes=1), "failing"),
        ]
        for age, expected in cases:
            with self.subTest(age=age):
                Heartbeat.objects.all().delete()
                beat_at("backup", NOW - age)
                self.assertEqual(health.check_backup(NOW)[0], expected)
        self.assertEqual(
            health.check_backup(NOW)[1], "Last uploaded 2 days ago. Backups have stopped."
        )


class PurgeCheckTests(TestCase):
    def test_never_ran_is_a_warning(self):
        self.assertEqual(health.check_purge(NOW), ("warning", "The click purge has not run yet."))

    def test_recent_run_is_ok_and_says_what_it_did(self):
        beat_at("purge_clicks", NOW - timedelta(hours=8), "deleted 12 clicks")
        self.assertEqual(
            health.check_purge(NOW), ("ok", "Last ran 8 hours ago and deleted 12 clicks.")
        )

    def test_missed_night_is_a_warning(self):
        beat_at("purge_clicks", NOW - timedelta(hours=27))
        self.assertEqual(
            health.check_purge(NOW),
            ("warning", "Last ran 27 hours ago. The nightly run was missed."),
        )


class DeployCheckTests(SimpleTestCase):
    @override_settings(DEPLOYED_AT="", DEPLOY_REVISION="")
    def test_no_record_is_a_warning(self):
        self.assertEqual(
            health.check_deploy(NOW), ("warning", "No deploy has been recorded on this server.")
        )

    @override_settings(DEPLOYED_AT="2026-12-05T09:00:00Z", DEPLOY_REVISION="5b719c1d2e3f")
    def test_recorded_deploy_is_ok_with_short_revision(self):
        self.assertEqual(
            health.check_deploy(NOW), ("ok", "Deployed 3 hours ago, revision 5b719c1.")
        )

    @override_settings(DEPLOYED_AT="yesterday", DEPLOY_REVISION="")
    def test_unreadable_time_is_a_warning(self):
        self.assertEqual(health.check_deploy(NOW)[0], "warning")


@own_cache
@override_settings(ASSISTANT_DAILY_TOKEN_BUDGET=1000, ASSISTANT_ENABLED=True)
class BudgetCheckTests(SimpleTestCase):
    def spend(self, tokens):
        caches["assistant_budget"].clear()
        ratelimit.add_spend(tokens)

    def test_thresholds(self):
        cases = [(0, "ok"), (799, "ok"), (800, "warning"), (999, "warning"), (1000, "failing")]
        for tokens, expected in cases:
            with self.subTest(tokens=tokens):
                self.spend(tokens)
                self.assertEqual(health.check_budget(NOW)[0], expected)

    def test_details(self):
        self.spend(850)
        self.assertEqual(
            health.check_budget(NOW)[1], "850 of 1,000 tokens used (85%). Close to the daily limit."
        )
        self.spend(1200)
        self.assertEqual(
            health.check_budget(NOW)[1],
            "1,200 of 1,000 tokens used (120%). The assistant is paused until midnight UTC.",
        )

    @override_settings(ASSISTANT_ENABLED=False)
    def test_switched_off_is_a_warning(self):
        self.spend(0)
        self.assertEqual(health.check_budget(NOW), ("warning", "The assistant is switched off."))


def tls_answer(not_after):
    """Mocks for one TLS handshake that serves a certificate ending then."""
    tls = mock.MagicMock()
    tls.__enter__.return_value.getpeercert.return_value = {
        "notAfter": not_after.strftime("%b %d %H:%M:%S %Y GMT")
    }
    context = mock.MagicMock()
    context.wrap_socket.return_value = tls
    return context


@override_settings(HEALTH_CERT_HOSTS=["www.example.test", "api.example.test"])
class CertificateCheckTests(SimpleTestCase):
    def run_with(self, days_by_host=None, error=None):
        days_by_host = days_by_host or {}

        def connect(address, timeout):
            self.assertEqual(address[1], 443)
            self.assertEqual(timeout, health.NETWORK_TIMEOUT)
            if error:
                raise error
            return mock.MagicMock()

        def context():
            ctx = mock.MagicMock()

            def wrap(sock, server_hostname):
                days = days_by_host[server_hostname]
                return tls_answer(NOW + timedelta(days=days, hours=1)).wrap_socket(sock)

            ctx.wrap_socket.side_effect = wrap
            return ctx

        with mock.patch("command.health.socket.create_connection", side_effect=connect), \
                mock.patch("command.health._context", side_effect=context):
            return health.check_certificates(NOW)

    def test_ok_names_the_soonest(self):
        self.assertEqual(
            self.run_with({"www.example.test": 80, "api.example.test": 45})[:2],
            ("ok", "Valid for 45 more days on api.example.test, the soonest to expire."),
        )

    def test_lists_every_host(self):
        *_, extra = self.run_with({"www.example.test": 80, "api.example.test": 5})
        self.assertEqual(extra, {"items": [
            {"host": "www.example.test", "days_left": 80,
             "expires_at": (NOW + timedelta(days=80, hours=1)).isoformat()},
            {"host": "api.example.test", "days_left": 5,
             "expires_at": (NOW + timedelta(days=5, hours=1)).isoformat()},
        ]})

    def test_a_host_that_does_not_answer_has_no_dates(self):
        *_, extra = self.run_with(error=socket.timeout("timed out"))
        self.assertEqual(
            extra["items"][0], {"host": "www.example.test", "expires_at": None, "days_left": None}
        )

    def test_thresholds(self):
        cases = [(21, "ok"), (20, "warning"), (7, "warning"), (6, "failing"), (0, "failing")]
        for days, expected in cases:
            with self.subTest(days=days):
                result = self.run_with({"www.example.test": 90, "api.example.test": days})
                self.assertEqual(result[0], expected)
        self.assertEqual(
            self.run_with({"www.example.test": 90, "api.example.test": 10})[1],
            "The certificate for api.example.test expires in 10 days.",
        )

    def test_timeout_is_failing(self):
        self.assertEqual(
            self.run_with(error=socket.timeout("timed out"))[:2],
            ("failing", "www.example.test did not answer over HTTPS. "
                        "api.example.test did not answer over HTTPS."),
        )

    def test_untrusted_certificate_is_failing(self):
        error = ssl.SSLCertVerificationError("certificate has expired")
        status_, detail, _ = self.run_with(error=error)
        self.assertEqual(status_, "failing")
        self.assertIn("The certificate for www.example.test is expired or not trusted.", detail)
        self.assertNotIn("certificate has expired", detail)

    @override_settings(HEALTH_CERT_HOSTS=[])
    def test_no_hosts_is_a_warning(self):
        status_, _, extra = health.check_certificates(NOW)
        self.assertEqual((status_, extra), ("warning", {"items": []}))


@override_settings(HEALTH_PHOENIX_URL="http://phoenix.internal:6006/healthz")
class ServiceCheckTests(SimpleTestCase):
    def get(self, **kwargs):
        with mock.patch("command.health.requests.get", **kwargs) as get:
            result = health.check_phoenix(NOW)
        return result, get

    def test_answer_is_ok(self):
        result, get = self.get(return_value=mock.Mock(status_code=200))
        self.assertEqual(result[0], "ok")
        self.assertRegex(result[1], r"^Phoenix answered in \d+ ms\.$")
        get.assert_called_once_with(
            "http://phoenix.internal:6006/healthz", timeout=health.NETWORK_TIMEOUT,
            allow_redirects=False,
        )

    def test_error_status_is_failing(self):
        result, _ = self.get(return_value=mock.Mock(status_code=503))
        self.assertEqual(result, ("failing", "Phoenix answered with an error (503)."))

    def test_timeout_is_failing(self):
        result, _ = self.get(side_effect=requests.ConnectTimeout("http://phoenix.internal"))
        self.assertEqual(result, ("failing", "Phoenix did not answer within 2 seconds."))

    def test_unreachable_is_failing_without_the_address(self):
        result, _ = self.get(side_effect=requests.ConnectionError("phoenix.internal refused"))
        self.assertEqual(result, ("failing", "Phoenix could not be reached."))

    @override_settings(HEALTH_UMAMI_URL="")
    def test_no_address_is_a_warning(self):
        self.assertEqual(health.check_umami(NOW), ("warning", "No address is set for Umami."))


class DatabaseCheckTests(TestCase):
    def test_answering_database_is_ok(self):
        status_, detail = health.check_database(NOW)
        self.assertEqual(status_, "ok")
        self.assertRegex(detail, r"^The database answered in \d+ ms\.$")

    def test_unapplied_migrations_are_a_warning(self):
        with mock.patch.object(health.MigrationExecutor, "migration_plan", return_value=[1, 2]):
            self.assertEqual(
                health.check_database(NOW),
                ("warning", "The database answers, but 2 migrations are not applied."),
            )


@own_cache
@override_settings(HEALTH_PHOENIX_URL="http://phoenix.internal:6006/healthz")
class HealthEndpointTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        caches["default"].clear()
        caches["assistant_budget"].clear()
        # CHECKS holds the functions themselves, so patch them there.
        self.patch_checks(
            certificates=lambda now: (
                "ok", "Valid for 60 more days on www.example.test, the soonest to expire.",
                {"items": [{"host": "www.example.test", "expires_at": None, "days_left": 60}]},
            ),
            phoenix=lambda now: ("ok", "Phoenix answered in 5 ms."),
            umami=lambda now: ("failing", "Umami could not be reached."),
        )

    def patch_checks(self, **replacements):
        self.calls = {name: 0 for name in replacements}

        def counted(name, fn):
            def run(now):
                self.calls[name] += 1
                return fn(now)
            return run

        table = [
            (cid, label, counted(cid, replacements[cid]) if cid in replacements else fn, remote)
            for cid, label, fn, remote in health.CHECKS
        ]
        patcher = mock.patch.object(health, "CHECKS", table)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_shape_order_and_worst_status(self):
        beat_at("backup", datetime.now(dt_timezone.utc) - timedelta(hours=2))
        body = self.client.get(HEALTH).json()
        self.assertEqual(set(body), {"status", "checked_at", "checks", "changes"})
        self.assertEqual(
            [c["id"] for c in body["checks"]],
            ["database", "deploy", "backup", "certificates", "purge", "budget", "phoenix", "umami"],
        )
        by_id = {c["id"]: c for c in body["checks"]}
        self.assertEqual(by_id["backup"]["status"], "ok")
        self.assertEqual(by_id["purge"]["detail"], "The click purge has not run yet.")
        self.assertEqual(by_id["umami"]["label"], "Analytics (Umami)")
        self.assertEqual(body["status"], "failing")
        for check in body["checks"]:
            extra = {"items"} if check["id"] == "certificates" else set()
            self.assertEqual(
                set(check),
                {"id", "label", "status", "detail", "checked_at", "since", "days"} | extra,
            )
            self.assertIn(check["status"], {"ok", "warning", "failing"})

    @override_settings(HEALTH_PHOENIX_URL="")
    def test_phoenix_is_left_out_without_an_address(self):
        body = self.client.get(HEALTH).json()
        self.assertEqual(
            [c["id"] for c in body["checks"]],
            ["database", "deploy", "backup", "certificates", "purge", "budget", "umami"],
        )
        self.assertEqual(self.calls["phoenix"], 0)

    def test_network_checks_are_cached_for_a_minute(self):
        self.client.get(HEALTH)
        self.client.get(HEALTH)
        self.assertEqual(self.calls, {"certificates": 1, "phoenix": 1, "umami": 1})
        caches["default"].clear()
        self.client.get(HEALTH)
        self.assertEqual(self.calls["phoenix"], 2)

    def test_a_crashing_check_fails_without_leaking(self):
        def boom(now):
            raise RuntimeError("password=hunter2 at /etc/secret")

        self.patch_checks(phoenix=boom)
        with self.assertLogs("command.health", "ERROR"):
            body = self.client.get(HEALTH).json()
        phoenix = next(c for c in body["checks"] if c["id"] == "phoenix")
        self.assertEqual(
            phoenix, {**phoenix, "status": "failing",
                      "detail": "This check could not run. The server log has the reason."},
        )
        self.assertNotIn("hunter2", json.dumps(body))
        self.assertNotIn("Traceback", json.dumps(body))

    def test_internal_addresses_never_appear(self):
        # The real Phoenix and Umami checks, pointed at addresses that fail.
        self.patch_checks(certificates=lambda now: ("ok", "fine"),
                          phoenix=health.check_phoenix, umami=health.check_umami)
        with override_settings(HEALTH_PHOENIX_URL="http://phoenix:6006/healthz",
                               HEALTH_UMAMI_URL="http://umami:3000/api/heartbeat"), \
                mock.patch("command.health.requests.get",
                           side_effect=requests.ConnectionError("http://phoenix:6006 refused")):
            text = self.client.get(HEALTH).content.decode()
        self.assertNotIn("phoenix:", text)
        self.assertNotIn("umami:", text)
        self.assertNotIn("6006", text)

    def test_reads_only(self):
        self.refused("post", HEALTH, status.HTTP_405_METHOD_NOT_ALLOWED)


class HealthAuthTests(ConsoleTestCase):
    def test_needs_a_signed_in_owner(self):
        with self.assertLogs("django.request", "WARNING"):
            response = self.client.get(HEALTH)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_staff_only(self):
        self.owner.is_staff = False
        self.owner.save()
        self.sign_in()
        with self.assertLogs("django.request", "WARNING"):
            response = self.client.get(HEALTH)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
