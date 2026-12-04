import re

from rest_framework import serializers

from .models import Contact

# The sender's name goes into the automatic reply, so it must not carry a
# link or extra lines. Otherwise the form becomes a way to mail anyone a
# message of the sender's choosing from this address.
_LINK = re.compile(r"(https?://|www\.|\b[\w-]+\.(com|net|org|io|ru|xyz|top|info|biz)\b)", re.I)


class CreateContactMSG(serializers.ModelSerializer):
    """
    Used to structure the creation of a contact message
    """
    name = serializers.CharField(max_length=100, trim_whitespace=True)
    message = serializers.CharField(max_length=5000, trim_whitespace=True)

    class Meta:
        model = Contact
        fields = ["name", "email", "message"]

    def validate_name(self, value):
        if any(ch in value for ch in "\r\n\t") or _LINK.search(value):
            raise serializers.ValidationError("Please enter just your name.")
        return value
