"""Checks the token Cloudflare Access signs for every console request.

Access sits in front of the console and adds a Cf-Access-Jwt-Assertion
header once the owner has signed in. The token is signed with the team's
rotating RS256 keys, published at /cdn-cgi/access/certs.
"""
from dataclasses import dataclass

import jwt
from django.conf import settings


class AccessDenied(Exception):
    """Its message is always our own text, never the client's, so it is
    safe to log."""


@dataclass(frozen=True)
class AccessIdentity:
    email: str
    subject: str


_client = None


def team_domain() -> str:
    """The Access team domain as a bare host.

    The setting is often pasted as a URL. A scheme or trailing slash would
    break both the certs URL and the issuer check, so they are dropped here.
    Empty still means not configured.
    """
    value = settings.CF_ACCESS_TEAM_DOMAIN.strip()
    for scheme in ("https://", "http://"):
        if value.lower().startswith(scheme):
            value = value[len(scheme):]
            break
    return value.rstrip("/")


def _jwk_client():
    # One client per process, so the key set is fetched once and cached
    # rather than on every request. The short timeout keeps a hung certs
    # endpoint from holding a worker thread for long.
    global _client
    url = f"https://{team_domain()}/cdn-cgi/access/certs"
    if _client is None or _client.uri != url:
        _client = jwt.PyJWKClient(url, cache_keys=True, timeout=5)
    return _client


def verify_access_jwt(token: str) -> AccessIdentity:
    team = team_domain()
    audience = settings.CF_ACCESS_AUD
    if not (team and audience):
        raise AccessDenied("Cloudflare Access is not configured")

    try:
        key = _jwk_client().get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=audience,
            issuer=f"https://{team}",
            options={"require": ["exp", "email", "sub"]},
            # Cloudflare's clock and ours can differ by a few seconds. With no
            # leeway, a token issued "in the future" by that much is refused.
            leeway=30,
        )
    except jwt.PyJWTError as exc:
        # The type only: PyJWT quotes parts of the token, such as the kid,
        # in its messages, and a newline there could forge a log line.
        raise AccessDenied(type(exc).__name__) from exc

    email = claims["email"]
    if not isinstance(email, str) or not email:
        raise AccessDenied("token has no usable email")
    return AccessIdentity(email=email, subject=claims["sub"])
