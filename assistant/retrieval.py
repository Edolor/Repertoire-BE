"""
pgvector retrieval. Only `is_embedded=True` rows with a non-null
embedding are eligible, so the Django-admin curation switch directly
controls what the assistant can ground on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.conf import settings
from pgvector.django import CosineDistance

from .llm import get_llm_client
from .models import Document


@dataclass
class Retrieved:
    source_url: str
    title: str
    chunk: str
    distance: float


TITLE_SUFFIX = re.compile(r"\s*\|\s*Aghoghomena Akasukpe\s*$")


def clean_title(title: str) -> str:
    """"Work | Aghoghomena Akasukpe" becomes "Work". Every page carries
    the name, so it tells the model and the reader nothing."""
    return TITLE_SUFFIX.sub("", re.sub(r"\s+", " ", title or "")).strip()


def retrieve(query: str, k: int | None = None) -> list[Retrieved]:
    k = k or settings.ASSISTANT_RETRIEVAL_K
    vector = (
        get_llm_client()
        .embed(query, model="default-embed", task_type="RETRIEVAL_QUERY")
        .vector
    )
    if not vector:
        return []

    qs = (
        Document.objects.filter(is_embedded=True, embedding__isnull=False)
        .defer("embedding")
        .annotate(distance=CosineDistance("embedding", vector))
        .order_by("distance")[:k]
    )
    return [
        Retrieved(
            source_url=d.source_url,
            title=d.title,
            chunk=d.chunk,
            distance=float(d.distance),
        )
        for d in qs
    ]


def build_context(items: list[Retrieved]) -> str:
    if not items:
        return ""
    # No leading [n] markers: the model echoes whatever delimiters it
    # sees, and we do not want bracket citations in the answer.
    blocks = []
    for r in items:
        head = clean_title(r.title) or r.source_url
        blocks.append(
            f"--- excerpt from {head} ({r.source_url}) ---\n{r.chunk}".strip()
        )
    return "\n\n".join(blocks)
