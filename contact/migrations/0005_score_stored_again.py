from django.db import migrations

# The rule learned the three kinds the form gets most. As in 0004 it sorts what
# is already stored, once. Binned messages are left where they are.
from contact.spam import looks_like_spam


def score_stored(apps, schema_editor):
    Contact = apps.get_model("contact", "Contact")
    rows = Contact.objects.filter(is_spam=False, deleted_at__isnull=True)
    rows = rows.values_list("pk", "name", "email", "message")
    spam = [pk for pk, name, email, message in rows if looks_like_spam(name, email, message)]
    Contact.objects.filter(pk__in=spam).update(is_spam=True)


class Migration(migrations.Migration):

    dependencies = [
        ("contact", "0004_score_stored_messages"),
    ]

    operations = [
        migrations.RunPython(score_stored, migrations.RunPython.noop),
    ]
