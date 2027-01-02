from urllib.parse import quote

from django.db.models.signals import post_save
from django.dispatch import receiver

from base import alerts
from contact.models import Contact


@receiver(post_save, sender=Contact)
def alert_owner(sender, instance, created, raw=False, **kwargs):
    # raw is set while loaddata restores a backup by hand. Those are old
    # messages and must not be announced again.
    if not created or raw:
        return
    # Spam waits in the console's spam box without a sound.
    if instance.is_spam:
        return
    alerts.send_soon(
        f"Message from {instance.name}",
        f"{instance.email}\n\n{instance.message}",
        path=f"/contact?id={instance.pk}",
        actions=[{"action": "view", "label": "Reply",
                  "url": f"mailto:{quote(instance.email, safe='@')}"}],
    )
