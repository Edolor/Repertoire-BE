"""
The only Django-side file that imports the Google GenAI SDK (the
llm-gateway service is the other, and the one used by default).

Swapping providers later (self-hosted Gemma, Claude, ...) means writing a
sibling client implementing `LLMClient` and changing one line in
`get_llm_client()`. No consumer changes.

Logical -> concrete model map lives here. Concrete ids are settings-driven
so they can be re-pinned without a code change once confirmed against the
live catalogue (`manage.py assistant_models`). Defaults target the
cheapest current Google text model; confirm with the real key before
relying on them.
"""

from __future__ import annotations

import logging
from typing import Iterator

from .base import CompletionChunk, CompletionRequest, EmbedResult, LLMClient
from .modelmap import resolve as _resolve_model

log = logging.getLogger("assistant.llm")


class GeminiClient(LLMClient):
    def __init__(self, api_key: str):
        # Imported lazily so the rest of the app (and the fake client /
        # tests) never require the SDK to be installed.
        from google import genai

        self._genai = genai
        self._client = genai.Client(api_key=api_key)

    def _resolve(self, logical: str) -> str:
        return _resolve_model(logical)

    def stream(self, req: CompletionRequest) -> Iterator[CompletionChunk]:
        from google.genai import types

        contents = [
            {"role": m.role, "parts": [{"text": m.content}]}
            for m in req.messages
        ]
        config = types.GenerateContentConfig(
            temperature=req.temperature,
            max_output_tokens=req.max_tokens,
        )
        if req.system_prompt:
            config.system_instruction = req.system_prompt

        last = None
        try:
            for chunk in self._client.models.generate_content_stream(
                model=self._resolve(req.model),
                contents=contents,
                config=config,
            ):
                text = getattr(chunk, "text", "") or ""
                last = chunk
                yield CompletionChunk(text=text)
        except Exception:
            log.exception("gemini stream failed (request_id=%s)", req.request_id)
            raise

        usage = getattr(last, "usage_metadata", None) if last else None
        yield CompletionChunk(
            finish_reason="stop",
            input_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
        )

    def embed(
        self, text: str, model: str = "default-embed", task_type=None, title=None
    ) -> EmbedResult:
        from django.conf import settings
        from google.genai import types

        cfg = {"output_dimensionality": settings.ASSISTANT_EMBED_DIM}
        if task_type:
            cfg["task_type"] = task_type
            if title and task_type == "RETRIEVAL_DOCUMENT":
                cfg["title"] = title
        result = self._client.models.embed_content(
            model=self._resolve(model),
            contents=text,
            config=types.EmbedContentConfig(**cfg),
        )
        # SDK shape has shifted across versions; tolerate both.
        embeddings = getattr(result, "embeddings", None)
        if embeddings:
            vec = list(embeddings[0].values)
        else:  # older shape
            vec = list(result.embedding.values)  # type: ignore[attr-defined]
        return EmbedResult(vector=vec)

    def list_models(self) -> list[str]:
        out: list[str] = []
        for m in self._client.models.list():
            name = getattr(m, "name", None) or str(m)
            out.append(name)
        return out
