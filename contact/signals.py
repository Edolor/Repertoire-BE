import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from contact.mail import contact_response, personal_message
from contact.models import Contact

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Contact)
def send_response(sender, instance, created, raw=False, **kwargs):
    # raw is set while loaddata restores a backup by hand. Those are old
    # messages and must not be mailed again.
    if not created or raw:
        return
    # The message is already saved, so a mail failure must not turn the
    # visitor's request into an error. Each mail is tried on its own, so a
    # refused reply address still lets the notification through.
    mails = [(personal_message, (instance.name, instance.email, instance.message, instance.is_spam))]
    # Spam gets no reply: it would only confirm that somebody reads this. The
    # owner still hears of it, in case the rule was wrong.
    if not instance.is_spam:
        mails.insert(0, (contact_response, (instance.name, instance.email)))
    for send, args in mails:
        try:
            send(*args)
        except Exception:
            logger.exception("%s failed for contact message %s", send.__name__, instance.pk)
