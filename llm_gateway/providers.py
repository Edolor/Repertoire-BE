"""
The model providers the gateway can call. ASSISTANT_PROVIDER picks one.

Each provider takes the gateway's own request body and hides its SDK:

  models() -> list of model ids
  embed(body) -> list of floats
  stream(body) -> generator of str pieces, then one Usage

A stream never yields an empty piece, so its first item is either real
text or, when the model said nothing, the Usage. SDKs are imported when a
provider is built, so only the chosen one is loaded.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterator, Optional, Union

log = logging.getLogger("llm-gateway")


@dataclass
class Usage:
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None


class GeminiProvider:
    name = "google"

    def __init__(self, api_key: str):
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(api_key=api_key)

    def models(self) -> list[str]:
        return [getattr(m, "name", None) or str(m) for m in self._client.models.list()]

    def embed(self, body: dict) -> list[float]:
        # gemini-embedding-001 is Matryoshka: request the exact width the
        # pgvector column expects (Django passes it). Native width is 3072,
        # which a pgvector HNSW index cannot hold (2000 dim cap); 768 keeps
        # the index valid.
        cfg = {}
        if body.get("output_dim"):
            cfg["output_dimensionality"] = int(body["output_dim"])
        # Documents and queries embed differently when the model is told
        # which is which.
        if body.get("task_type"):
            cfg["task_type"] = str(body["task_type"])
            if body.get("title") and cfg["task_type"] == "RETRIEVAL_DOCUMENT":
                cfg["title"] = str(body["title"])
        kw = {"model": body["model"], "contents": body["text"]}
        if cfg:
            kw["config"] = self._types.EmbedContentConfig(**cfg)
        res = self._client.models.embed_content(**kw)
        embs = getattr(res, "embeddings", None)
        return list(embs[0].values) if embs else list(res.embedding.values)

    def stream(self, body: dict) -> Iterator[Union[str, Usage]]:
        config = self._types.GenerateContentConfig(
            temperature=float(body.get("temperature", 0.4)),
            max_output_tokens=int(body.get("max_tokens", 1024)),
        )
        if body.get("system_prompt"):
            config.system_instruction = body["system_prompt"]
        contents = [
            {"role": m["role"], "parts": [{"text": m["content"]}]}
            for m in body.get("messages", [])
        ]
        last = None
        for chunk in self._client.models.generate_content_stream(
            model=body["model"], contents=contents, config=config
        ):
            last = chunk
            text = getattr(chunk, "text", "") or ""
            if text:
                yield text
        usage = getattr(last, "usage_metadata", None)
        yield Usage(
            getattr(usage, "prompt_token_count", None),
            getattr(usage, "candidates_token_count", None),
        )


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str):
        from openai import OpenAI

        # The gateway does its own retries (see _with_retry in app.py).
        self._client = OpenAI(api_key=api_key, max_retries=0, timeout=60.0)

    def models(self) -> list[str]:
        return [m.id for m in self._client.models.list()]

    def embed(self, body: dict) -> list[float]:
        # No task type or title here: OpenAI has neither, and each chunk
        # already opens with its page title.
        kw = {"model": body["model"], "input": body["text"]}
        if body.get("output_dim"):
            kw["dimensions"] = int(body["output_dim"])
        return list(self._client.embeddings.create(**kw).data[0].embedding)

    def stream(self, body: dict) -> Iterator[Union[str, Usage]]:
        messages = []
        if body.get("system_prompt"):
            messages.append({"role": "system", "content": body["system_prompt"]})
        for m in body.get("messages", []):
            role = "assistant" if m["role"] == "model" else m["role"]
            messages.append({"role": role, "content": m["content"]})
        usage = Usage()
        for chunk in self._client.chat.completions.create(
            model=body["model"],
            messages=messages,
            temperature=float(body.get("temperature", 0.4)),
            max_completion_tokens=int(body.get("max_tokens", 1024)),
            # Thinking counts against the output limit. The classifier is
            # allowed 8 tokens, so with thinking on it would return nothing,
            # and the backend reads an empty label as "allowed".
            reasoning_effort="none",
            stream=True,
            stream_options={"include_usage": True},
        ):
            # The usage arrives in a last chunk that has no choices.
            if chunk.usage:
                usage = Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.finish_reason in ("length", "content_filter"):
                log.warning("%s ended early: %s", body["model"], choice.finish_reason)
            if choice.delta.content:
                yield choice.delta.content
        yield usage


# ASSISTANT_PROVIDER value -> (class, the variable that holds its key)
PROVIDERS = {
    "gemini": (GeminiProvider, "GOOGLE_API_KEY"),
    "openai": (OpenAIProvider, "OPENAI_API_KEY"),
}
