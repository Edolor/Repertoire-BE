from django.db import models
from uuid import uuid4
from django.utils import timezone


class Contact(models.Model):
    id = models.UUIDField(default=uuid4, primary_key=True, unique=True)
    name = models.CharField(max_length=150, blank=False, null=False)
    email = models.EmailField(blank=False, null=False)
    message = models.TextField(blank=False, null=False)
    created = models.DateTimeField(default=timezone.now)
    ip_address = models.CharField(max_length=170, null=True, blank=True)
    # Set when the owner opens the message in the console; empty means unread.
    read_at = models.DateTimeField(null=True, blank=True)
    # Scored when the message arrives; the owner can overrule it.
    is_spam = models.BooleanField(default=False, db_default=False)
    # In the bin since. purge_contacts deletes it for good after 30 days.
    deleted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.name} -- {self.email}"
