import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from contact.mail import contact_response, personal_message
from contact.models import Contact

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Contact)
def send_response(sender, instance, created, **kwargs):
    if not created:
        return
    # The message is already saved, so a mail failure must not turn the
    # visitor's request into an error. It is logged instead of hidden.
    try:
        contact_response(instance.name, instance.email)
        personal_message(instance.name, instance.email, instance.message)
    except Exception:
        logger.exception("Contact mail failed for message %s", instance.pk)
