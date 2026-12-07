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
    # A value pasted with a trailing newline would make requests refuse the
    # header, so surrounding whitespace is dropped before anything else.
    values = {
        name: getattr(settings, name).strip()
        for name in ("SITE_REVALIDATE_URL", "SITE_REVALIDATE_SECRET")
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        # Names only, never values.
        logger.warning("About not refreshed: %s unset", " and ".join(missing))
        return False
    url = values["SITE_REVALIDATE_URL"]
    secret = values["SITE_REVALIDATE_SECRET"]

    try:
        response = requests.post(
            url,
            json={"path": "/about"},
            headers={"x-revalidate-secret": secret},
            timeout=TIMEOUT_SECONDS,
            # requests keeps custom headers on a redirect, so following one
            # would hand the secret to wherever it points.
            allow_redirects=False,
            # The timeout applies per socket read, so a site trickling its
            # body could hold the write open far longer. Streaming means the
            # body is never read. A slow status line is still bounded only
            # per read, not overall.
            stream=True,
        )
    except Exception as exc:
        # Broad on purpose: a bad URL raises ValueError-style errors, not
        # just requests ones, and none of them may fail the edit. The type
        # only: some messages quote a header value, which here is the secret.
        logger.warning("About not refreshed: %s", type(exc).__name__)
        return False

    # Closing hands the unread connection back rather than leaving it open.
    with response:
        status_code = response.status_code

    if 300 <= status_code < 400:
        logger.warning(
            "About not refreshed: site answered %s, redirect not followed",
            status_code,
        )
        return False
    if not 200 <= status_code < 300:
        logger.warning("About not refreshed: site answered %s", status_code)
        return False
    return True
