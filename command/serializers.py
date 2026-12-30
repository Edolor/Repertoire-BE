import logging
from zoneinfo import ZoneInfo

from django.db import models
from django.utils import timezone
from rest_framework import serializers

from about.models import Experience, Honour
from assistant.models import Document, Message
from base.drive_links import DriveImageField
from contact.models import Contact

from .conversations import BLOCK_LABELS, OUTCOMES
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
    """Messages are read only, apart from read or unread and spam or not."""

    read = serializers.BooleanField(write_only=True, required=False)

    class Meta:
        model = Contact
        fields = ["id", "name", "email", "message", "created", "read_at", "is_spam",
                  "deleted_at", "read"]
        read_only_fields = ["id", "name", "email", "message", "created", "read_at", "deleted_at"]

    def validate(self, attrs):
        # Both are optional on their own, but a PATCH has to change something.
        if not attrs:
            raise serializers.ValidationError({"read": ["Send read or is_spam."]})
        return attrs

    def update(self, instance, validated_data):
        if "is_spam" in validated_data:
            instance.is_spam = validated_data["is_spam"]
        if "read" in validated_data:
            if not validated_data["read"]:
                instance.read_at = None
            elif instance.read_at is None:
                # Opening it again keeps the time it was first read.
                instance.read_at = timezone.now()
        instance.save(update_fields=["is_spam", "read_at"])
        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["read"] = instance.read_at is not None
        return data


def _one_of(*options):
    """An optional query filter with a fixed set of values."""
    return serializers.ChoiceField(
        options,
        allow_blank=True,
        default="",
        error_messages={"invalid_choice": f"Use one of: {', '.join(options)}."},
    )


class TimeZoneFilterSerializer(serializers.Serializer):
    # Whose midnight a day starts at.
    tz = serializers.CharField(allow_blank=True, default="")

    def validate_tz(self, name):
        try:
            return ZoneInfo(name or "UTC")
        except (KeyError, ValueError, OSError):
            # OSError: a folder of zones ("America"), or a name too long.
            raise serializers.ValidationError("Use a time zone like America/Toronto.")


class ConversationFilterSerializer(TimeZoneFilterSerializer):
    q = serializers.CharField(allow_blank=True, default="")
    outcome = _one_of(*OUTCOMES)
    review = _one_of("unreviewed", Message.GOOD, Message.BAD)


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
    review = serializers.CharField()


class MessageSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    role = serializers.CharField()
    content = serializers.CharField()
    blocked_reason = serializers.CharField()
    input_tokens = serializers.IntegerField(allow_null=True)
    output_tokens = serializers.IntegerField(allow_null=True)
    created_at = serializers.DateTimeField()
    block_detail = serializers.CharField()
    block_label = serializers.SerializerMethodField()
    sources = serializers.JSONField()
    verdict = serializers.CharField()
    review_note = serializers.CharField()

    def get_block_label(self, message):
        # A guard added without words still shows as its code.
        return BLOCK_LABELS.get(message.block_detail, message.block_detail)


class ReviewSerializer(serializers.ModelSerializer):
    """The owner's verdict on one answer. Nothing else on it can change."""

    review_note = serializers.CharField(allow_blank=True, max_length=4000)

    class Meta:
        model = Message
        fields = ["verdict", "review_note"]

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Send a verdict or a review_note.")
        return attrs

    def to_representation(self, instance):
        return MessageSerializer(instance).data


class ReviewExportFilterSerializer(serializers.Serializer):
    verdict = _one_of(Message.GOOD, Message.BAD)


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


class AuditFilterSerializer(serializers.Serializer):
    area = serializers.CharField(allow_blank=True, default="")
    model = serializers.CharField(allow_blank=True, default="")
    object_id = serializers.CharField(allow_blank=True, default="")
    before = serializers.CharField(allow_blank=True, default="")


class DocumentFilterSerializer(serializers.Serializer):
    q = serializers.CharField(allow_blank=True, default="")
    state = _one_of("excluded", "no_vector")
    source = serializers.CharField(allow_blank=True, default="")

    def validate(self, attrs):
        if not any(attrs.values()):
            raise serializers.ValidationError(
                {"source": "Choose a source, a state, or words to search for."}
            )
        return attrs


class SourceSwitchSerializer(serializers.Serializer):
    source_url = serializers.CharField(max_length=500)
    is_embedded = serializers.BooleanField()


class DocumentSwitchSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField())
    is_embedded = serializers.BooleanField()


class IngestRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = IngestRun
        fields = [
            "id", "started_at", "finished_at", "status", "started_by", "dry_run",
            "output", "changes",
        ]
        read_only_fields = [
            "id", "started_at", "finished_at", "status", "started_by", "output", "changes",
        ]
