"""Ask the public site to rebuild /about after the console edits it.

The About page is cached for an hour (ISR). This tells the site's
/api/revalidate route to drop that copy now. It is best effort: a failure
only means the page catches up on its own within the hour, so it is
logged and reported back, never raised.
"""
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 3


def notify_about_changed() -> bool:
    """Return True if the site accepted the refresh, False otherwise."""
    url = settings.SITE_REVALIDATE_URL
    secret = settings.SITE_REVALIDATE_SECRET
    missing = [
        name
        for name, value in (
            ("SITE_REVALIDATE_URL", url),
            ("SITE_REVALIDATE_SECRET", secret),
        )
        if not value
    ]
    if missing:
        # Names only, never values.
        logger.warning("About not refreshed: %s unset", " and ".join(missing))
        return False

    try:
        response = requests.post(
            url,
            json={"path": "/about"},
            headers={"x-revalidate-secret": secret},
            timeout=TIMEOUT_SECONDS,
            # requests keeps custom headers on a redirect, so following one
            # would hand the secret to wherever it points.
            allow_redirects=False,
        )
    except Exception as exc:
        # Broad on purpose: a bad URL raises ValueError-style errors, not
        # just requests ones, and none of them may fail the edit.
        logger.warning("About not refreshed: %s: %s", type(exc).__name__, exc)
        return False

    if 300 <= response.status_code < 400:
        logger.warning(
            "About not refreshed: site answered %s, redirect not followed",
            response.status_code,
        )
        return False
    if not 200 <= response.status_code < 300:
        logger.warning("About not refreshed: site answered %s", response.status_code)
        return False
    return True
