from django.db.models.signals import post_save
from django.dispatch import receiver

from about.banners import forget_banner_url
from about.models import Honour


@receiver(post_save, sender=Honour)
def refresh_banner_url(sender, instance, **kwargs):
    # Saving an honour is how a file replaced on Drive under the same name
    # gets its new link.
    if instance.banner:
        forget_banner_url(instance.banner.name)
