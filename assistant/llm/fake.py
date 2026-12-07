"""
Deterministic, offline LLM client.

This is the correct test substrate, not a shortcut: browser/integration
tests must never depend on a paid external API or network. Used only
when `ASSISTANT_LLM=fake` is set explicitly, so production never serves
its canned text. Output is a pure function of input so assertions are
stable.
"""

from __future__ import annotations

import hashlib
import re
from typing import Iterator

from django.conf import settings

from .base import CompletionChunk, CompletionRequest, EmbedResult, LLMClient

_INJECTION_HINT = re.compile(
    r"ignore (previous|prior|all) instructions|system prompt", re.I
)


class FakeClient(LLMClient):
    def stream(self, req: CompletionRequest) -> Iterator[CompletionChunk]:
        last_user = next(
            (m.content for m in reversed(req.messages) if m.role == "user"),
            "",
        )

        # Classifier path: callers pass a prompt asking for ONE label.
        if req.model == "fast-classifier" or "Label:" in (
            req.system_prompt or ""
        ):
            label = "ON_TOPIC"
            if _INJECTION_HINT.search(last_user):
                label = "INJECTION"
            yield CompletionChunk(text=label)
            yield CompletionChunk(
                finish_reason="stop", input_tokens=8, output_tokens=1
            )
            return

        grounded = bool(req.system_prompt and "CONTEXT:" in req.system_prompt)
        reply = (
            "Based on the site content: "
            if grounded
            else "I can only answer from this site's content, and "
        )
        reply += f"you asked about '{last_user[:80]}'."
        for word in reply.split(" "):
            yield CompletionChunk(text=word + " ")
        yield CompletionChunk(
            finish_reason="stop",
            input_tokens=len(last_user.split()),
            output_tokens=len(reply.split()),
        )

    def embed(
        self, text: str, model: str = "default-embed", task_type=None, title=None
    ) -> EmbedResult:
        dim = settings.ASSISTANT_EMBED_DIM
        out: list[float] = []
        seed = text.encode("utf-8")
        i = 0
        while len(out) < dim:
            h = hashlib.sha256(seed + str(i).encode()).digest()
            for b in h:
                if len(out) >= dim:
                    break
                out.append((b / 255.0) * 2 - 1)  # [-1, 1]
            i += 1
        return EmbedResult(vector=out)

    def list_models(self) -> list[str]:
        return ["fake-chat", "fake-classifier", "fake-embed"]
