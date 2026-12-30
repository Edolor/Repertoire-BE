from django.db.models.signals import post_save
from django.dispatch import receiver

from about.models import Honour
from base.drive_links import forget_drive_url


@receiver(post_save, sender=Honour)
def refresh_banner_link(sender, instance, **kwargs):
    forget_drive_url(instance.banner)
