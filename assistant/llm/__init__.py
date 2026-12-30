"""
The seam. Consumers call `get_llm_client()` and nothing else from here.

Selection: an explicit `ASSISTANT_LLM` setting wins ("fake", "gemini" or
"gateway"). Left empty, the gateway is used when the key of the chosen
ASSISTANT_PROVIDER is set (GOOGLE_API_KEY or OPENAI_API_KEY).
With neither, `llm_configured()` is False and `get_llm_client()` raises
LLMUnavailable, so the endpoint can answer 503 instead of serving canned
text from the fake client.
"""

from __future__ import annotations

import logging

from django.conf import settings

from .base import (
    CompletionChunk,
    CompletionRequest,
    EmbedResult,
    LLMClient,
    Message,
)
from .fake import FakeClient

log = logging.getLogger("assistant.llm")

_client: LLMClient | None = None


class LLMUnavailable(RuntimeError):
    """No model is configured (no ASSISTANT_LLM and no provider key)."""


def _mode() -> str:
    mode = (getattr(settings, "ASSISTANT_LLM", "") or "").lower()
    if mode:
        return mode
    return "gateway" if settings.ASSISTANT_API_KEY else ""


def llm_configured() -> bool:
    return _mode() in ("fake", "gemini", "gateway")


def get_llm_client() -> LLMClient:
    global _client
    if _client is not None:
        return _client

    mode = _mode()
    key = getattr(settings, "GOOGLE_API_KEY", "") or ""

    if mode == "fake":
        log.info("assistant LLM: fake client")
        _client = FakeClient()
        return _client

    if mode not in ("gemini", "gateway"):
        raise LLMUnavailable(
            "No assistant model configured: set ASSISTANT_PROVIDER and its "
            "key (GOOGLE_API_KEY or OPENAI_API_KEY), or "
            "ASSISTANT_LLM=fake for offline work."
        )

    # In-process Gemini SDK. Only viable where the SDK is installed (NOT
    # the Django image, by design). Kept for local experiments / future
    # consolidation behind the same interface.
    if mode == "gemini":
        try:
            from .gemini import GeminiClient

            _client = GeminiClient(api_key=key)
            log.info("assistant LLM: in-process gemini client")
            return _client
        except Exception as exc:
            log.exception("gemini client init failed")
            raise LLMUnavailable("in-process gemini client failed") from exc

    # Default real path: the isolated gateway sidecar.
    from .http_gateway import HttpLLMClient, gateway_url

    _client = HttpLLMClient(gateway_url())
    log.info("assistant LLM: http gateway client (%s)", gateway_url())
    return _client


def reset_llm_client() -> None:
    """Test hook."""
    global _client
    _client = None


__all__ = [
    "get_llm_client",
    "llm_configured",
    "reset_llm_client",
    "LLMUnavailable",
    "LLMClient",
    "CompletionRequest",
    "CompletionChunk",
    "EmbedResult",
    "Message",
]
