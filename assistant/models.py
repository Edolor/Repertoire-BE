"""
Data layer for the site assistant.

`Document`  - one retrievable chunk of site content, plus its embedding.
              `is_embedded` is the curation switch: when False the chunk
              is kept (so re-toggling is cheap) but excluded from retrieval.
`Conversation` / `Message` - persisted turns. `Message.blocked_reason`
              is the guardrail audit trail; without it the guardrails
              cannot be tuned and the "visible guardrail" demo has no data.

The embedding column dimension is fixed at the schema level (a pgvector
column has a static width). It MUST match the embedding model's output.
Either provider's model is asked for 768 (ASSISTANT_EMBED_DIM). If a
different width is configured, change EMBED_DIM and generate a new
migration.
"""

import uuid

from django.db import models
from django.utils import timezone
from pgvector.django import VectorField, HnswIndex

EMBED_DIM = 768


class Document(models.Model):
    source_url = models.URLField(max_length=500)
    title = models.CharField(max_length=300, blank=True)
    chunk = models.TextField()
    # sha256 of (source_url + chunk); the idempotency key for ingestion.
    content_hash = models.CharField(max_length=64, unique=True, db_index=True)
    # Curation switch (Django admin). Kept rows, excluded from retrieval.
    is_embedded = models.BooleanField(default=True, db_index=True)
    embedding = VectorField(dimensions=EMBED_DIM, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            HnswIndex(
                name="assistant_doc_embed_hnsw",
                fields=["embedding"],
                m=16,
                ef_construction=64,
                opclasses=["vector_cosine_ops"],
            )
        ]

    def __str__(self):
        return f"{self.title or self.source_url} :: {self.chunk[:60]}"


class Conversation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Client-supplied UUID. UX continuity only, NEVER a rate-limit key.
    visitor_id = models.CharField(max_length=128, db_index=True, blank=True)
    flagged_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"conv {self.id} ({self.visitor_id or 'anon'})"


class Message(models.Model):
    ROLE_CHOICES = (("user", "user"), ("model", "model"))
    GOOD, BAD = "good", "bad"
    VERDICTS = ((GOOD, "good"), (BAD, "bad"))

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    role = models.CharField(max_length=8, choices=ROLE_CHOICES)
    content = models.TextField(blank=True)
    # Empty == allowed. Otherwise the guardrail reason / abort cause.
    blocked_reason = models.CharField(max_length=64, blank=True)
    input_tokens = models.IntegerField(null=True, blank=True)
    output_tokens = models.IntegerField(null=True, blank=True)
    # Which guard stopped a blocked answer ("link", say). blocked_reason
    # only says that it was cut off.
    block_detail = models.CharField(max_length=64, blank=True, default="", db_default="")
    # Pages the answer was given: [{"title", "url"}].
    sources = models.JSONField(default=list, blank=True, db_default=[])
    # The owner's review of an answer, set in the console.
    verdict = models.CharField(
        max_length=4, choices=VERDICTS, blank=True, default="", db_default=""
    )
    # What was wrong, and what the answer should have said.
    review_note = models.TextField(blank=True, default="", db_default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [
            models.Index(
                fields=["conversation", "created_at"],
                name="assistant_m_convers_idx",
            )
        ]

    def __str__(self):
        tag = self.blocked_reason or "ok"
        return f"[{self.role}/{tag}] {self.content[:60]}"
