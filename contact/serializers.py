import re
import unicodedata

from rest_framework import serializers

from .models import Contact

# The sender's name goes into the automatic reply, so it may only look like
# a name: letters, spaces and the punctuation names use. That keeps links
# and spam text out of mail sent from this address.
_NAME_PUNCTUATION = set(" .'\u2019-,")
_DOMAIN_LIKE = re.compile(r"\w\.\w{2,}")


def _looks_like_a_name(value):
    if _DOMAIN_LIKE.search(value):
        return False
    return all(
        ch in _NAME_PUNCTUATION or unicodedata.category(ch)[0] in ("L", "M")
        for ch in value
    )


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
        if not _looks_like_a_name(value):
            raise serializers.ValidationError("Please enter just your name.")
        return value
