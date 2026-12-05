"""Shared setup for console tests: a local RSA key standing in for
Cloudflare's, tokens signed with it, and an owner account.

The JWKS client is swapped for a real PyJWKClient that reads its key set
from memory, so the kid lookup and RS256 check still run for real and
nothing goes over the network.
"""
import base64
import hashlib
import hmac
import json
import time
from unittest import mock

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.test import override_settings
from jwt.algorithms import RSAAlgorithm
from rest_framework.test import APITestCase

from account.models import User

TEAM_DOMAIN = "t.cloudflareaccess.com"
AUD = "aud123"
ISSUER = f"https://{TEAM_DOMAIN}"
KID = "test-key-1"
OWNER_EMAIL = "me@aghoghomena.com"

SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
# Same kid, different key: what a forged token would look like.
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

PUBLIC_JWK = {
    **RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True),
    "kid": KID,
    "alg": "RS256",
    "use": "sig",
}

# Configured the way production is, with the dev shortcut off.
access_settings = override_settings(
    CF_ACCESS_TEAM_DOMAIN=TEAM_DOMAIN,
    CF_ACCESS_AUD=AUD,
    COMMAND_DEV_EMAIL="",
    DEBUG=False,
)

# Local development: no Cloudflare settings, DEBUG on, a dev email set.
dev_settings = override_settings(
    CF_ACCESS_TEAM_DOMAIN="",
    CF_ACCESS_AUD="",
    COMMAND_DEV_EMAIL=OWNER_EMAIL,
    DEBUG=True,
)


def make_token(email=OWNER_EMAIL, *, aud=AUD, iss=ISSUER, exp_delta=300,
               key=SIGNING_KEY, kid=KID, sub="owner-sub", algorithm="RS256",
               omit=(), issued_delta=0):
    """Sign a token shaped like the one Cloudflare Access sends.

    Pass email=None, or name claims in omit, to leave claims out.
    issued_delta moves iat and nbf, to stand in for a skewed clock.
    algorithm="HS256-public-key" forges the classic key confusion attack:
    an HMAC signature keyed with the RSA public key's PEM.
    """
    now = int(time.time())
    claims = {
        "aud": [aud],
        "iss": iss,
        "sub": sub,
        "iat": now + issued_delta,
        "nbf": now + issued_delta,
        "exp": now + exp_delta,
        "type": "app",
    }
    if email is not None:
        claims["email"] = email
    for name in omit:
        claims.pop(name, None)
    headers = {"kid": kid}
    if algorithm == "none":
        key = None
    if algorithm == "HS256-public-key":
        return _forge_hs256(claims, headers)
    return jwt.encode(claims, key, algorithm=algorithm, headers=headers)


def _forge_hs256(claims, headers):
    # PyJWT refuses to use a PEM as an HMAC secret, so sign by hand.
    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    secret = SIGNING_KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", **headers}).encode())
    payload = b64(json.dumps(claims).encode())
    signing_input = header + b"." + payload
    signature = b64(hmac.new(secret, signing_input, hashlib.sha256).digest())
    return (signing_input + b"." + signature).decode()


def fake_jwk_client():
    client = jwt.PyJWKClient(f"{ISSUER}/cdn-cgi/access/certs", cache_keys=True)
    client.fetch_data = lambda: {"keys": [PUBLIC_JWK]}
    return client


def patch_jwk_client():
    return mock.patch("command.access._jwk_client", return_value=fake_jwk_client())


def make_owner(email=OWNER_EMAIL, **fields):
    fields.setdefault("is_staff", True)
    return User.objects.create(email=email, **fields)


@access_settings
class ConsoleTestCase(APITestCase):
    """Production-like settings, the fake key set and a staff owner.

    Call sign_in() to send a valid token with every request.
    """

    def setUp(self):
        super().setUp()
        patcher = patch_jwk_client()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.owner = make_owner()

    def sign_in(self, email=OWNER_EMAIL, **token_args):
        self.client.credentials(
            HTTP_CF_ACCESS_JWT_ASSERTION=make_token(email, **token_args)
        )


@dev_settings
class DevConsoleTestCase(APITestCase):
    """Signed in through the local dev path, sending the console header.

    Call without_console_header() to drop the header for a test.
    """

    def setUp(self):
        super().setUp()
        self.owner = make_owner()
        self.client.credentials(HTTP_X_CONSOLE="1")

    def without_console_header(self):
        self.client.credentials()

    def refused(self, method, url, code, **kwargs):
        # Django logs every 4xx; catching it keeps the test output clean.
        with self.assertLogs("django.request", "WARNING"):
            response = getattr(self.client, method)(url, **kwargs)
        self.assertEqual(response.status_code, code, response.content)
        return response
