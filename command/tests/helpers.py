"""Shared setup for console tests: a local RSA key standing in for
Cloudflare's, tokens signed with it, and an owner account.

The JWKS client is swapped for a real PyJWKClient that reads its key set
from memory, so the kid lookup and RS256 check still run for real and
nothing goes over the network.
"""
import time
from unittest import mock

import jwt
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
               key=SIGNING_KEY, kid=KID, sub="owner-sub", algorithm="RS256"):
    """Sign a token shaped like the one Cloudflare Access sends.

    Pass email=None to leave the claim out.
    """
    now = int(time.time())
    claims = {
        "aud": [aud],
        "iss": iss,
        "sub": sub,
        "iat": now,
        "nbf": now,
        "exp": now + exp_delta,
        "type": "app",
    }
    if email is not None:
        claims["email"] = email
    if algorithm == "none":
        key = None
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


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
