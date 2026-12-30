import logging

from django.db import models
from django.utils import timezone
from rest_framework import serializers

from about.models import Experience, Honour
from assistant.models import Document
from base.drive_links import DriveImageField
from contact.models import Contact

from .models import IngestRun

logger = logging.getLogger(__name__)


# The public About serializers show the type's label; the console works
# with the stored code ("w"/"e", "a"/"c") so it can write it back.
class ExperienceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Experience
        fields = "__all__"
        read_only_fields = ["created_at"]

    def validate(self, attrs):
        # Only when a date is being set, so an older row with dates the
        # wrong way round can still have its text edited.
        if "start_date" in attrs or "end_date" in attrs:
            start = attrs.get("start_date", getattr(self.instance, "start_date", None))
            end = attrs.get("end_date", getattr(self.instance, "end_date", None))
            if start and end and end < start:
                raise serializers.ValidationError(
                    {"end_date": "End date must be on or after the start date."}
                )
        return attrs


class BannerField(DriveImageField):
    """An image field whose URL may be missing.

    The banner lives on Google Drive, and the first request for its URL
    after a save is a live Drive call. If Drive errors, the banner shows
    as null rather than failing the response: after a write that response
    is built once the row and its audit entry have committed, and a 500
    there would also skip the site refresh.
    """

    def to_representation(self, value):
        try:
            return super().to_representation(value)
        except Exception as exc:
            # The type only; a storage error can carry request details.
            logger.warning("Honour banner URL unavailable: %s", type(exc).__name__)
            return None


class HonourSerializer(serializers.ModelSerializer):
    # Swapped in for the model's ImageField so the banner keeps the
    # field's own options (required, validators) from the model.
    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        models.ImageField: BannerField,
    }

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


class ConversationSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField()
    first_question = serializers.CharField(allow_null=True)
    outcome = serializers.CharField()
    refusal_stage = serializers.CharField()
    last_reason = serializers.CharField(allow_null=True)
    message_count = serializers.IntegerField()
    refusals = serializers.IntegerField()
    input_tokens = serializers.IntegerField(allow_null=True)
    output_tokens = serializers.IntegerField(allow_null=True)


class MessageSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    role = serializers.CharField()
    content = serializers.CharField()
    blocked_reason = serializers.CharField()
    input_tokens = serializers.IntegerField(allow_null=True)
    output_tokens = serializers.IntegerField(allow_null=True)
    created_at = serializers.DateTimeField()


class ConversationDetailSerializer(ConversationSerializer):
    messages = serializers.SerializerMethodField()

    def get_messages(self, conversation):
        rows = conversation.messages.order_by("created_at", "id")
        return MessageSerializer(rows, many=True).data


class DocumentSerializer(serializers.ModelSerializer):
    """Only the curation switch can change. The text comes from ingest_site
    and is matched to it by content_hash, so an edited chunk would keep the
    vector and hash of the text it replaced."""

    has_vector = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ["id", "source_url", "title", "chunk", "is_embedded", "has_vector", "updated_at"]
        read_only_fields = ["id", "source_url", "title", "chunk", "has_vector", "updated_at"]

    def get_has_vector(self, document):
        return document.embedding is not None


class SourceSwitchSerializer(serializers.Serializer):
    source_url = serializers.CharField(max_length=500)
    is_embedded = serializers.BooleanField()


class IngestRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = IngestRun
        fields = ["id", "started_at", "finished_at", "status", "started_by", "dry_run", "output"]
        read_only_fields = ["id", "started_at", "finished_at", "status", "started_by", "output"]
