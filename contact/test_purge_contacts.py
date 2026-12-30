import io
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from contact.models import Contact


def purge():
    out = io.StringIO()
    call_command("purge_contacts", stdout=out)
    return out.getvalue()


class PurgeContactsTests(TestCase):
    def add(self, name, binned_days_ago=None, **fields):
        now = timezone.now()
        binned = None if binned_days_ago is None else now - timedelta(days=binned_days_ago)
        # A year old, so only the time in the bin can decide.
        [row] = Contact.objects.bulk_create([Contact(
            name=name, email="a@example.com", message="Hi",
            created=now - timedelta(days=365), deleted_at=binned, **fields)])
        return row

    def test_deletes_only_what_was_binned_over_30_days_ago(self):
        self.add("kept")
        self.add("spam", is_spam=True)
        self.add("just binned", 0)
        self.add("nearly", 29.9)
        self.add("due", 30.1)
        self.add("long ago", 200)
        self.assertIn("deleted 2 message(s)", purge())
        self.assertEqual(
            set(Contact.objects.values_list("name", flat=True)),
            {"kept", "spam", "just binned", "nearly"})

    def test_output_names_nobody(self):
        # It goes to a log file on the server.
        self.add("Ada Lovelace", 40)
        self.assertNotIn("Ada", purge())

    def test_empty_bin(self):
        self.assertIn("deleted 0 message(s)", purge())
