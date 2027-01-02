from django.core.management.base import BaseCommand, CommandError

from base import alerts


class Command(BaseCommand):
    help = "Send the owner's phone an alert, for the scripts on the server."

    def add_arguments(self, parser):
        parser.add_argument("title")
        parser.add_argument("text")

    def handle(self, *args, title, text, **opts):
        if not alerts.send(title, text, path="/health"):
            raise CommandError("the alert was not sent")
