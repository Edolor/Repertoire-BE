"""
Single source of the logical -> concrete model map. Used by every
LLMClient implementation so the mapping (and re-pinning via env) lives in
one place: Django settings.
"""

from django.conf import settings


def resolve(logical: str) -> str:
    return {
        "default-chat": settings.ASSISTANT_MODEL_CHAT,
        "fast-classifier": settings.ASSISTANT_MODEL_CLASSIFIER,
        "default-embed": settings.ASSISTANT_MODEL_EMBED,
    }.get(logical, logical)
