from django.test import SimpleTestCase, override_settings
from rest_framework import status

from command import access

from .helpers import (
    OTHER_KEY,
    OWNER_EMAIL,
    ConsoleTestCase,
    access_settings,
    dev_settings,
    make_owner,
    make_token,
)


class WhoAmITests(ConsoleTestCase):
    url = "/command/whoami/"

    def get(self, token=None):
        headers = {} if token is None else {"HTTP_CF_ACCESS_JWT_ASSERTION": token}
        return self.client.get(self.url, **headers)

    def get_refused(self, token=None, code=status.HTTP_401_UNAUTHORIZED):
        # Django logs every 4xx and 5xx, and a rejected token logs its
        # reason too. Catching them at the root keeps the run quiet.
        with self.assertLogs(level="WARNING"):
            response = self.get(token)
        self.assertEqual(response.status_code, code)
        return response

    def assertRefused(self, token=None, code=status.HTTP_401_UNAUTHORIZED):
        response = self.get_refused(token, code)
        # Only an error message comes back, never account data.
        self.assertEqual(list(response.json()), ["detail"])
        self.assertNotIn(OWNER_EMAIL, response.content.decode().lower())
        if code == status.HTTP_401_UNAUTHORIZED:
            self.assertEqual(response["WWW-Authenticate"], "CloudflareAccess")

    def test_valid_token_returns_email(self):
        response = self.get(make_token())
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"email": OWNER_EMAIL})

    def test_missing_header_401(self):
        self.assertRefused()

    def test_bad_signature_401(self):
        self.assertRefused(make_token(key=OTHER_KEY))

    def test_unsigned_token_401(self):
        self.assertRefused(make_token(algorithm="none"))

    def test_expired_401(self):
        self.assertRefused(make_token(exp_delta=-60))

    def test_small_clock_skew_200(self):
        # Cloudflare's clock running a few seconds ahead of ours must not
        # lock the owner out.
        response = self.get(make_token(issued_delta=10))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_leeway_does_not_save_an_expired_token(self):
        self.assertRefused(make_token(exp_delta=-60))
        self.assertRefused(make_token(issued_delta=120))

    def test_wrong_audience_401(self):
        self.assertRefused(make_token(aud="someone-elses-app"))

    def test_wrong_issuer_401(self):
        self.assertRefused(make_token(iss="https://evil.cloudflareaccess.com"))

    def test_token_without_email_401(self):
        self.assertRefused(make_token(email=None))

    def test_token_without_expiry_401(self):
        self.assertRefused(make_token(omit=("exp",)))

    def test_token_without_subject_401(self):
        self.assertRefused(make_token(omit=("sub",)))

    def test_unknown_key_id_401(self):
        self.assertRefused(make_token(kid="not-a-cloudflare-key"))

    def test_hs256_signed_with_public_key_401(self):
        self.assertRefused(make_token(algorithm="HS256-public-key"))

    def test_refusal_logs_reason_but_not_token(self):
        token = make_token(key=OTHER_KEY)
        with self.assertLogs("command.authentication", "WARNING") as logs:
            self.assertRefused(token)
        output = "\n".join(logs.output)
        self.assertIn("console sign-in refused: InvalidSignatureError", output)
        self.assertNotIn(token, output)
        self.assertNotIn(token.split(".")[2], output)

    def test_refusal_log_carries_no_client_text(self):
        # PyJWT quotes the kid as sent, so a newline in it could forge a log
        # line of its own, and a huge kid would be logged in full.
        kid = "x\nconsole sign-in accepted: me@aghoghomena.com " + "k" * 5000
        with self.assertLogs("command.authentication", "WARNING") as logs:
            self.assertRefused(make_token(kid=kid))
        [record] = logs.records
        message = record.getMessage()
        self.assertNotIn("\n", message)
        self.assertNotIn("sign-in accepted", message)
        self.assertNotIn("kkkk", message)
        self.assertLess(len(message), 200)

    def test_unknown_email_401(self):
        self.assertRefused(make_token("stranger@example.com"))

    def test_non_staff_403(self):
        self.owner.is_staff = False
        self.owner.save()
        self.assertRefused(make_token(), status.HTTP_403_FORBIDDEN)

    def test_inactive_401(self):
        self.owner.is_active = False
        self.owner.save()
        self.assertRefused(make_token())

    def test_email_case_insensitive_200(self):
        response = self.get(make_token("Me@AghoghOmena.com"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"email": OWNER_EMAIL})

    def test_two_accounts_differing_in_case_401(self):
        # The lookup ignores case, so a second row would make the token
        # ambiguous. Refuse it rather than sign in as whichever comes first.
        make_owner("Me@aghoghomena.com")
        self.assertRefused(make_token())

    def test_not_configured_503(self):
        for missing in ("CF_ACCESS_AUD", "CF_ACCESS_TEAM_DOMAIN"):
            with self.subTest(missing=missing), override_settings(**{missing: ""}):
                response = self.get_refused(make_token(), status.HTTP_503_SERVICE_UNAVAILABLE)
                self.assertIn("console not configured", response.content.decode())

    def test_team_domain_with_scheme_or_slash_200(self):
        # The issuer check still matches when the setting is pasted as a URL.
        for team in ("https://t.cloudflareaccess.com/", "http://t.cloudflareaccess.com",
                     "t.cloudflareaccess.com//"):
            with self.subTest(team=team), override_settings(CF_ACCESS_TEAM_DOMAIN=team):
                response = self.get(make_token())
                self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_team_domain_of_only_a_scheme_503(self):
        for team in ("https://", "http:///"):
            with self.subTest(team=team), override_settings(CF_ACCESS_TEAM_DOMAIN=team):
                response = self.get_refused(make_token(), status.HTTP_503_SERVICE_UNAVAILABLE)
                self.assertIn("console not configured", response.content.decode())

    @dev_settings
    def test_dev_email_used_when_debug(self):
        response = self.get()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json(), {"email": OWNER_EMAIL})

    @override_settings(DEBUG=False, COMMAND_DEV_EMAIL=OWNER_EMAIL)
    def test_dev_email_ignored_without_debug(self):
        self.assertRefused()

    @override_settings(DEBUG=False, COMMAND_DEV_EMAIL=OWNER_EMAIL,
                       CF_ACCESS_TEAM_DOMAIN="", CF_ACCESS_AUD="")
    def test_dev_email_without_debug_does_not_open_unconfigured_console(self):
        self.get_refused(code=status.HTTP_503_SERVICE_UNAVAILABLE)

    def test_sign_in_helper_sends_a_valid_token(self):
        self.sign_in()
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_200_OK)


@access_settings
class JWKClientTests(SimpleTestCase):
    def setUp(self):
        access._client = None
        self.addCleanup(setattr, access, "_client", None)

    def test_client_fetches_keys_with_a_short_timeout(self):
        # A hung certs endpoint must not tie up a worker thread for long.
        client = access._jwk_client()
        self.assertEqual(client.uri, "https://t.cloudflareaccess.com/cdn-cgi/access/certs")
        self.assertEqual(client.timeout, 5)

    def test_client_url_ignores_a_scheme_or_trailing_slash(self):
        for team in ("https://t.cloudflareaccess.com/", "HTTPS://t.cloudflareaccess.com",
                     "http://t.cloudflareaccess.com//"):
            with self.subTest(team=team), override_settings(CF_ACCESS_TEAM_DOMAIN=team):
                self.assertEqual(
                    access._jwk_client().uri,
                    "https://t.cloudflareaccess.com/cdn-cgi/access/certs",
                )
