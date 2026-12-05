from django.utils import timezone
from rest_framework import serializers

from about.models import Experience, Honour
from contact.models import Contact


# The public About serializers show the type's label; the console works
# with the stored code ("w"/"e", "a"/"c") so it can write it back.
class ExperienceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Experience
        fields = "__all__"
        read_only_fields = ["created_at"]


class HonourSerializer(serializers.ModelSerializer):
    class Meta:
        model = Honour
        fields = "__all__"
        read_only_fields = ["created_at"]


class ContactSerializer(serializers.ModelSerializer):
    """Messages are read only, apart from marking them read or unread."""

    read = serializers.BooleanField(write_only=True)

    class Meta:
        model = Contact
        fields = ["id", "name", "email", "message", "created", "read_at", "read"]
        read_only_fields = ["id", "name", "email", "message", "created", "read_at"]

    def validate(self, attrs):
        # PATCH makes every field optional, but read is the only thing to change.
        if "read" not in attrs:
            raise serializers.ValidationError({"read": ["This field is required."]})
        return attrs

    def update(self, instance, validated_data):
        if not validated_data["read"]:
            instance.read_at = None
        elif instance.read_at is None:
            # Opening it again keeps the time it was first read.
            instance.read_at = timezone.now()
        instance.save(update_fields=["read_at"])
        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["read"] = instance.read_at is not None
        return data
