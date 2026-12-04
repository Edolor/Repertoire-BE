import re
import unicodedata

from rest_framework import serializers

from .models import Contact

# The sender's name goes into the automatic reply, so it may only look like
# a name (or a name and company): letters, digits, spaces and the punctuation
# names use. No slashes, colons or @, and nothing shaped like a domain, so a
# link can't ride along in mail sent from this address.
_NAME_PUNCTUATION = set(".,'&()-`\u00b4\u2019\u2010\u2011")
_JOINERS = {"\u200c", "\u200d"}  # used inside Persian and Indic names
# Any letters or digits on both sides of a dot (two or more after it) look
# like a domain in any script or case; so does digit.digit (an IP). "J. R."
# and "Ph.D" still pass. "St.John" needs a space, which the message says.
_DOMAIN_LIKE = re.compile(r"[\w\u200c\u200d]\.[\w\u200c\u200d]{2,}|\d\.\d")


def _looks_like_a_name(value):
    if _DOMAIN_LIKE.search(value):
        return False
    for ch in value:
        kind = unicodedata.category(ch)
        if kind[0] in ("L", "M", "N") or kind == "Zs":
            continue
        if ch in _NAME_PUNCTUATION or ch in _JOINERS:
            continue
        return False
    return True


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
