from django.db import migrations

# The live rule, not a copy: this only sorts what is already stored, once,
# and the owner can overrule it in the console.
from contact.spam import looks_like_spam


def score_stored(apps, schema_editor):
    Contact = apps.get_model("contact", "Contact")
    rows = Contact.objects.filter(is_spam=False).values_list("pk", "name", "email", "message")
    spam = [pk for pk, name, email, message in rows if looks_like_spam(name, email, message)]
    Contact.objects.filter(pk__in=spam).update(is_spam=True)


class Migration(migrations.Migration):

    dependencies = [
        ('contact', '0003_spam_and_bin'),
    ]

    operations = [
        # Nothing to undo: rolling back 0003 drops the column.
        migrations.RunPython(score_stored, migrations.RunPython.noop),
    ]
