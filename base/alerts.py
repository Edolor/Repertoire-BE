"""Alerts to the owner's phone, through the ntfy server next to this app.

Off until NTFY_URL, NTFY_TOPIC and NTFY_TOKEN are all set. Nothing here ever
raises: whatever an alert is about is already stored and shown in the console.
"""
import json
import logging
import os
import threading

import requests

logger = logging.getLogger(__name__)

CONSOLE = "https://command.aghoghomena.com"
# ntfy refuses a longer text when it cannot store it as a file.
MAX_BYTES = 4000
CUT = "\n\n(Cut short. The rest is in the console.)"


def _fit(text):
    raw = text.encode()
    if len(raw) <= MAX_BYTES:
        return text
    return raw[: MAX_BYTES - len(CUT.encode())].decode(errors="ignore") + CUT


def send(title, text, path="/", actions=()):
    """Send one alert and wait for the answer. True if ntfy took it."""
    url, topic, token = (os.getenv(name) for name in ("NTFY_URL", "NTFY_TOPIC", "NTFY_TOKEN"))
    if not (url and topic and token):
        return False
    try:
        # The text goes as the plain body. Wrapped in JSON, a long message with
        # many quotes or emoji grows past what ntfy accepts. The title is not a
        # header, because visitors write part of it, in any script.
        requests.post(
            f"{url}/{topic}",
            data=_fit(text).encode(),
            params={"title": title, "click": CONSOLE + path, "actions": json.dumps(list(actions))},
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        ).raise_for_status()
    except requests.RequestException as exc:
        # Only the kind of failure: the rest can quote the message.
        logger.error("alert not sent: %s", type(exc).__name__)
        return False
    return True


def send_soon(*args, **kwargs):
    """The same, without keeping a visitor waiting for it."""
    threading.Thread(target=send, args=args, kwargs=kwargs).start()
