"""Runs ingest_site in a background thread for the console.

The command's output goes onto the IngestRun row as it is written, so the
console can show progress while it runs. What changed is added at the end. A run still marked running after
STALE_AFTER was cut off (the server restarted, say) and is closed as failed
before a new one starts.
"""
import io
import threading
import time
from datetime import timedelta

from django.core.management import call_command
from django.db import connection
from django.db.models import F, Value
from django.db.models.functions import Concat
from django.utils import timezone

from .models import IngestRun

# Keeps the row small: the end of the output is what says how it went.
OUTPUT_LIMIT = 20_000
STALE_AFTER = timedelta(hours=1)
STALE_NOTE = "\nStopped: the server restarted before this run finished."


def _tail(text: str) -> str:
    return text if len(text) <= OUTPUT_LIMIT else text[-OUTPUT_LIMIT:]


class _RowWriter(io.TextIOBase):
    """Collects the command's output and saves it to the run's row, at most
    once a second while it runs."""

    def __init__(self, pk):
        self.pk = pk
        self.parts = []
        self.saved_at = 0.0

    def writable(self):
        return True

    def write(self, text):
        self.parts.append(text)
        now = time.monotonic()
        if now - self.saved_at >= 1.0:
            self.saved_at = now
            IngestRun.objects.filter(pk=self.pk).update(output=_tail(self.text()))
        return len(text)

    def text(self) -> str:
        return "".join(self.parts)


def run(pk) -> None:
    """Run ingest_site for this row and record how it ended."""
    ingest = IngestRun.objects.get(pk=pk)
    writer = _RowWriter(pk)
    args = ["--dry-run"] if ingest.dry_run else []
    status = IngestRun.FAILED
    changes = {}
    try:
        call_command(
            "ingest_site", *args, stdout=writer, stderr=writer, changes=changes
        )
        status = IngestRun.SUCCEEDED
    except Exception as exc:  # the console shows it; the log keeps the trace
        writer.write(f"\nFailed: {exc}")
    finally:
        IngestRun.objects.filter(pk=pk).update(
            status=status,
            finished_at=timezone.now(),
            output=_tail(writer.text()),
            changes=changes,
        )


def _thread_main(pk) -> None:
    try:
        run(pk)
    finally:
        # The thread opened its own database connection; give it back.
        connection.close()


def launch(pk) -> None:
    threading.Thread(target=_thread_main, args=(pk,), daemon=True).start()


def close_stale() -> int:
    cutoff = timezone.now() - STALE_AFTER
    return IngestRun.objects.filter(
        status=IngestRun.RUNNING, started_at__lt=cutoff
    ).update(
        status=IngestRun.FAILED,
        finished_at=timezone.now(),
        output=Concat(F("output"), Value(STALE_NOTE)),
    )
