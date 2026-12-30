"""The checks behind the console's Health page.

Each check answers ok, warning or failing with one short sentence for the
owner. The sentence never carries an internal address, a secret or an
exception's text: the page is the only reader, and it only needs to know
what to look at. Anything unexpected is logged here and shown as "could
not run".

The network checks (certificates, Phoenix, Umami) run side by side with
short timeouts and are cached for a minute, so the page answers in about
two seconds at worst and a burst of refreshes does not repeat them.

What the page says about the past comes from the samples `manage.py
sample_health` stores every hour, never from the checks themselves.
"""
import logging
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as dt_timezone

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F, Value, Window
from django.db.models.functions import Lag
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .days import day_number, day_start, last_days
from .models import Heartbeat, HealthSample
from .usage import budget_today

logger = logging.getLogger(__name__)

OK, WARNING, FAILING = "ok", "warning", "failing"
_RANK = {OK: 0, WARNING: 1, FAILING: 2}
# A day on which a check stored no sample.
NONE = "none"

NETWORK_TIMEOUT = 2  # seconds, for each TLS handshake and HTTP request
CACHE_SECONDS = 60
CACHE_PREFIX = "health:v2:"

BACKUP_WARN = timedelta(hours=26)
BACKUP_FAIL = timedelta(hours=50)
PURGE_WARN = timedelta(hours=26)
CERT_WARN_DAYS = 21
CERT_FAIL_DAYS = 7
BUDGET_WARN_SHARE = 0.8
SLOW_DATABASE_MS = 1000

HISTORY_DAYS = 30
CHANGES_SHOWN = 20


def _plural(n, one, many=None):
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def ago(delta: timedelta) -> str:
    """"5 minutes ago", "3 hours ago", "2 days ago"."""
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{_plural(seconds // 60, 'minute')} ago"
    if seconds < 2 * 86400:
        return f"{_plural(seconds // 3600, 'hour')} ago"
    return f"{_plural(seconds // 86400, 'day')} ago"


# Checks that read the database or settings. Cheap, so never cached.


def check_database(now):
    started = time.monotonic()
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    ms = round((time.monotonic() - started) * 1000)
    executor = MigrationExecutor(connection)
    pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if pending:
        waiting = _plural(len(pending), "migration is", "migrations are")
        return (WARNING, f"The database answers, but {waiting} not applied.")
    if ms >= SLOW_DATABASE_MS:
        return (WARNING, f"The database answered slowly ({ms:,} ms).")
    return (OK, f"The database answered in {ms:,} ms.")


def check_deploy(now):
    raw = settings.DEPLOYED_AT.strip()
    if not raw:
        return (WARNING, "No deploy has been recorded on this server.")
    deployed = parse_datetime(raw)
    if deployed is None:
        return (WARNING, "The recorded deploy time could not be read.")
    if timezone.is_naive(deployed):
        deployed = deployed.replace(tzinfo=dt_timezone.utc)
    revision = settings.DEPLOY_REVISION.strip()[:7]
    tail = f", revision {revision}" if revision else ""
    return (OK, f"Deployed {ago(now - deployed)}{tail}.")


def _heartbeat(name):
    return Heartbeat.objects.filter(name=name).first()


def check_backup(now):
    beat = _heartbeat(Heartbeat.BACKUP)
    if beat is None:
        return (WARNING, "The backup has not run yet.")
    age = now - beat.last_ok_at
    line = f"Last uploaded {ago(age)}."
    if age > BACKUP_FAIL:
        return (FAILING, f"{line} Backups have stopped.")
    if age > BACKUP_WARN:
        return (WARNING, f"{line} The nightly backup was missed.")
    return (OK, line)


def check_purge(now):
    beat = _heartbeat(Heartbeat.PURGE_CLICKS)
    if beat is None:
        return (WARNING, "The click purge has not run yet.")
    age = now - beat.last_ok_at
    did = f" and {beat.last_detail}" if beat.last_detail else ""
    line = f"Last ran {ago(age)}{did}."
    if age > PURGE_WARN:
        return (WARNING, f"{line} The nightly run was missed.")
    return (OK, line)


def check_budget(now):
    numbers = budget_today()
    budget, spent = numbers["budget"], numbers["spent_today"]
    if not settings.ASSISTANT_ENABLED:
        return (WARNING, "The assistant is switched off.")
    if budget <= 0:
        return (WARNING, "No daily token budget is set.")
    share = spent / budget
    used = f"{spent:,} of {budget:,} tokens used ({share:.0%})"
    if share >= 1:
        return (FAILING, f"{used}. The assistant is paused until midnight UTC.")
    if share >= BUDGET_WARN_SHARE:
        return (WARNING, f"{used}. Close to the daily limit.")
    return (OK, f"{used}.")


# Checks that go over the network: run side by side, cached for a minute.


def _context():
    return ssl.create_default_context()


def _expiry(host):
    """When the certificate the host serves expires, read from a TLS
    handshake. Raises on no answer or on a certificate that fails checks."""
    with socket.create_connection((host, 443), timeout=NETWORK_TIMEOUT) as sock:
        with _context().wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert()
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), dt_timezone.utc)


def _one_certificate(host, now):
    """(status, detail, item) for one hostname. The item's dates are None
    when no certificate could be read."""
    unread = {"host": host, "expires_at": None, "days_left": None}
    try:
        expires = _expiry(host)
    except ssl.SSLCertVerificationError:
        return FAILING, f"The certificate for {host} is expired or not trusted.", unread
    except (OSError, ssl.SSLError):
        # Timeouts, refused connections and failed lookups are all OSError.
        return FAILING, f"{host} did not answer over HTTPS.", unread
    days = (expires - now).days
    item = {"host": host, "expires_at": expires.isoformat(), "days_left": days}
    expiry = f"The certificate for {host} expires in {_plural(days, 'day')}."
    if days < CERT_FAIL_DAYS:
        return FAILING, expiry, item
    if days < CERT_WARN_DAYS:
        return WARNING, expiry, item
    return OK, f"Valid for {_plural(days, 'more day')} on {host}, the soonest to expire.", item


def check_certificates(now):
    hosts = settings.HEALTH_CERT_HOSTS
    if not hosts:
        return (WARNING, "No hostnames are set to check.", {"items": []})
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        found = list(pool.map(lambda host: _one_certificate(host, now), hosts))
    extra = {"items": [item for _, _, item in found]}
    worst = max((status for status, _, _ in found), key=_RANK.__getitem__)
    if worst == OK:
        _, detail, _ = min(found, key=lambda f: f[2]["days_left"])
        return (OK, detail, extra)
    return (worst, " ".join(detail for status, detail, _ in found if status == worst), extra)


def _answers(name, url):
    if not url:
        return (WARNING, f"No address is set for {name}.")
    started = time.monotonic()
    try:
        response = requests.get(url, timeout=NETWORK_TIMEOUT, allow_redirects=False)
    except requests.Timeout:
        return (FAILING, f"{name} did not answer within {NETWORK_TIMEOUT} seconds.")
    except requests.RequestException:
        return (FAILING, f"{name} could not be reached.")
    ms = round((time.monotonic() - started) * 1000)
    if response.status_code >= 400:
        return (FAILING, f"{name} answered with an error ({response.status_code}).")
    return (OK, f"{name} answered in {ms:,} ms.")


def check_phoenix(now):
    return _answers("Phoenix", settings.HEALTH_PHOENIX_URL)


def check_umami(now):
    return _answers("Umami", settings.HEALTH_UMAMI_URL)


# (id, label, check, goes over the network), in the order the page shows them.
CHECKS = [
    ("database", "API and database", check_database, False),
    ("deploy", "Last deploy", check_deploy, False),
    ("backup", "Database backup", check_backup, False),
    ("certificates", "HTTPS certificates", check_certificates, True),
    ("purge", "Nightly click purge", check_purge, False),
    ("budget", "Assistant budget today", check_budget, False),
    ("phoenix", "Traces (Phoenix)", check_phoenix, True),
    ("umami", "Analytics (Umami)", check_umami, True),
]


def _checks():
    """The checks to run. Phoenix is optional: with no address it is left out
    rather than shown as a problem nobody can act on."""
    return [c for c in CHECKS if c[0] != "phoenix" or settings.HEALTH_PHOENIX_URL]


def _run(check_id, label, check, now):
    """One check's row. A check may add fields of its own to it, as a third
    value (the certificates check lists its hosts)."""
    extra = {}
    try:
        status, detail, *rest = check(now)
        if rest:
            extra = rest[0]
    except Exception:
        logger.exception("health check %s could not run", check_id)
        status, detail = FAILING, "This check could not run. The server log has the reason."
    return {
        "id": check_id,
        "label": label,
        "status": status,
        "detail": detail,
        "checked_at": now.isoformat(),
        **extra,
    }


def _run_cached(check_id, label, check, now):
    key = CACHE_PREFIX + check_id
    hit = cache.get(key)
    if hit is not None:
        return hit
    result = _run(check_id, label, check, now)
    cache.set(key, result, CACHE_SECONDS)
    return result


def run_checks(now=None) -> dict:
    now = now or timezone.now()
    table = _checks()
    results = {}
    network = [c for c in table if c[3]]
    with ThreadPoolExecutor(max_workers=len(network)) as pool:
        # The network checks start first and run while the database ones
        # work on this thread, which owns the connection.
        pending = {
            check_id: pool.submit(_run_cached, check_id, label, check, now)
            for check_id, label, check, _ in network
        }
        for check_id, label, check, remote in table:
            if not remote:
                results[check_id] = _run(check_id, label, check, now)
        for check_id, future in pending.items():
            results[check_id] = future.result()
    checks = [results[check_id] for check_id, *_ in table]
    worst = max((c["status"] for c in checks), key=_RANK.__getitem__)
    return {"status": worst, "checked_at": now.isoformat(), "checks": checks}


# The past, from HealthSample.


def _samples():
    """Samples of the checks the page shows now. A check that was removed or
    switched off keeps its rows for a while, but nobody can act on them."""
    return HealthSample.objects.filter(name__in=[check_id for check_id, *_ in _checks()])


def latest_samples() -> dict:
    """The newest sample of each check, by check id."""
    rows = _samples().order_by("name", "-at", "-id").distinct("name")
    return {row.name: row for row in rows}


def latest_status() -> dict:
    """The page's state as last sampled, for the summary. Runs no check."""
    rows = latest_samples().values()
    checked_at = max((row.at for row in rows), default=None)
    return {
        "status": max((row.status for row in rows), key=_RANK.__getitem__, default=OK),
        "attention": sum(row.status != OK for row in rows),
        # None: nothing has been sampled yet, so the status says nothing.
        "checked_at": checked_at and checked_at.isoformat(),
    }


def _status_starts():
    """The samples whose status differs from the one before, newest first.
    `was` is that earlier status, empty for a check's first sample."""
    before = Window(
        Lag("status", default=Value("")),
        partition_by=F("name"),
        order_by=[F("at").asc(), F("id").asc()],
    )
    return list(
        _samples()
        .annotate(was=before)
        .exclude(was=F("status"))
        .order_by("-at", "-id")
        .values("name", "status", "was", "at")
    )


def _worse(one, other):
    return max(one, other, key=_RANK.__getitem__)


def _worst_by_day(days, zone) -> dict:
    """{(check id, date): worst status sampled that day}"""
    rows = (
        _samples()
        .filter(at__gte=day_start(days[0], zone))
        .annotate(day=day_number("at", days, zone))
        .values_list("name", "day", "status")
        .distinct()
    )
    worst = {}
    for name, number, status in rows:
        key = name, days[number - 1]
        worst[key] = _worse(worst.get(key, OK), status)
    return worst


def _mark_last_days(worst, starts, zone):
    """Count each status towards the day it ended on as well. It lasts until
    the sample that shows another one, which can be the first of a new day.
    A day with no sample of its own stays not recorded."""
    ended = {}
    for start in starts:  # newest first
        name = start["name"]
        end = ended.get(name)
        ended[name] = start["at"]
        if end is None:
            continue
        # One that ended at midnight did not reach the new day.
        key = name, (end - timedelta.resolution).astimezone(zone).date()
        if key in worst:
            worst[key] = _worse(worst[key], start["status"])


def with_history(body: dict, now=None, zone=None) -> dict:
    """run_checks()'s answer plus what the samples say: since when each check
    has its status, its last 30 days, and the latest changes.

    With a zone the days are that zone's, and a day is marked by every status
    it saw, also one left over from the day before. Without, they are UTC
    days and only the samples taken on a day count."""
    now = now or timezone.now()
    days = last_days(HISTORY_DAYS, zone or dt_timezone.utc, now)
    starts = _status_starts()
    current = {}
    for start in starts:
        current.setdefault(start["name"], start)
    worst = _worst_by_day(days, zone or dt_timezone.utc)
    if zone:
        _mark_last_days(worst, starts, zone)
    labels = {check_id: label for check_id, label, *_ in CHECKS}

    def since(check):
        # The check may have changed after the last sample. Then no sample
        # says when, and an older run of the same status would mislead.
        start = current.get(check["id"])
        if start is None or start["status"] != check["status"]:
            return None
        return start["at"].isoformat()

    return {
        **body,
        "checks": [
            {
                **check,
                "since": since(check),
                "days": [
                    {"date": day.isoformat(), "status": worst.get((check["id"], day), NONE)}
                    for day in days
                ],
            }
            for check in body["checks"]
        ],
        "changes": [
            {
                "name": start["name"],
                "label": labels[start["name"]],
                "from": start["was"],
                "to": start["status"],
                "at": start["at"].isoformat(),
            }
            for start in starts
            if start["was"]
        ][:CHANGES_SHOWN],
    }
