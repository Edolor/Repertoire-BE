"""
Curation + audit surface (Django admin only, per product decision).

Document: the owner picks what the assistant may ground on by toggling
`is_embedded`. Conversation/Message are read-only so the guardrail audit
trail (blocked_reason) can be reviewed and tuned, never edited.
"""

from django.contrib import admin, messages
from django.core.management import call_command

from .models import Conversation, Document, Message


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "source_url",
        "is_embedded",
        "has_vector",
        "chunk_preview",
        "updated_at",
    )
    list_filter = ("is_embedded", "source_url")
    search_fields = ("title", "source_url", "chunk")
    list_per_page = 50
    # Content comes from ingest_site and is matched to it by content_hash,
    # so only the curation switch is editable here. An edited chunk would
    # keep the vector and hash of the text it replaced.
    fields = (
        "is_embedded",
        "source_url",
        "title",
        "chunk",
        "content_hash",
        "created_at",
        "updated_at",
    )
    readonly_fields = fields[1:]
    actions = ("include_in_assistant", "exclude_from_assistant", "reingest")

    # Documents come from ingest_site, which also deletes any it did not
    # produce, so a hand-made one would have no vector and not last.
    def has_add_permission(self, request):
        return False

    @admin.display(boolean=True, description="vector")
    def has_vector(self, obj):
        return obj.embedding is not None

    @admin.display(description="chunk")
    def chunk_preview(self, obj):
        return (obj.chunk[:90] + "...") if len(obj.chunk) > 90 else obj.chunk

    @admin.action(description="Include selected in the assistant", permissions=["change"])
    def include_in_assistant(self, request, queryset):
        n = queryset.update(is_embedded=True)
        self.message_user(request, f"{n} document(s) now retrievable.")

    @admin.action(description="Exclude selected from the assistant", permissions=["change"])
    def exclude_from_assistant(self, request, queryset):
        n = queryset.update(is_embedded=False)
        self.message_user(
            request, f"{n} document(s) excluded from retrieval."
        )

    @admin.action(description="Re-ingest site content now", permissions=["change"])
    def reingest(self, request, queryset):
        try:
            call_command("ingest_site")
            self.message_user(request, "Re-ingest complete.")
        except Exception as exc:  # surfaced to the admin, logged by Django
            self.message_user(
                request, f"Re-ingest failed: {exc}", level=messages.ERROR
            )


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    can_delete = False
    readonly_fields = (
        "role",
        "content",
        "blocked_reason",
        "input_tokens",
        "output_tokens",
        "created_at",
    )

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "visitor_id", "flagged_count", "created_at")
    list_filter = ("created_at",)
    search_fields = ("id", "visitor_id")
    readonly_fields = ("id", "visitor_id", "flagged_count", "created_at")
    inlines = (MessageInline,)

    def has_add_permission(self, request):
        return False


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ("role", "blocked_reason", "short", "created_at")
    list_filter = ("role", "blocked_reason", "created_at")
    search_fields = ("content",)
    readonly_fields = tuple(
        f.name for f in Message._meta.fields
    )

    @admin.display(description="content")
    def short(self, obj):
        return (obj.content[:80] + "...") if len(obj.content) > 80 else obj.content

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
