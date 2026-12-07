from django.core.management.base import BaseCommand, CommandError

from command.heartbeat import record
from command.models import Heartbeat


class Command(BaseCommand):
    help = (
        "Record that a scheduled job just finished well, for the console's "
        "Health page. scripts/dump_to_s3.sh runs `heartbeat backup` after a "
        "successful upload."
    )

    def add_arguments(self, parser):
        parser.add_argument("name", choices=[name for name, _ in Heartbeat.NAMES])
        parser.add_argument("--detail", default="", help="A short line to keep with it.")

    def handle(self, *args, name, detail, **opts):
        try:
            beat = record(name, detail)
        except Exception as exc:
            # The caller decides what a failure means; the backup script
            # only logs it.
            raise CommandError(f"could not record {name}: {type(exc).__name__}") from exc
        self.stdout.write(f"{name} recorded at {beat.last_ok_at:%Y-%m-%d %H:%M:%S} UTC")
