"""
LLMClient that talks to the internal `llm-gateway` sidecar over the
docker network. This is the default real client: the Gemini SDK lives in
the gateway's isolated image so Django keeps its pinned google-auth==1.35
(django-googledrive-storage) untouched.

Wire format with the gateway is private and simple:
  POST /stream  -> NDJSON: many {"text": "..."} then
                   {"done": true, "input_tokens": N, "output_tokens": M}
                   or a single {"error": "..."}
  POST /embed   -> {"vector": [...]}
  GET  /models  -> {"models": [...]}
The gateway is internal-only (compose `expose`, never `ports`), so it
adds no public origin and no CSP surface.

Every call carries the current trace as a W3C `traceparent` header, so the
gateway's spans join the request's trace. With tracing off the header is
simply not sent.
"""

from __future__ import annotations

import json
import logging
from typing import Iterator

import requests
from django.conf import settings

from .. import tracing
from .base import CompletionChunk, CompletionRequest, EmbedResult, LLMClient
from .modelmap import resolve as _resolve_model

log = logging.getLogger("assistant.llm")


class HttpLLMClient(LLMClient):
    def __init__(self, base_url: str):
        self._base = base_url.rstrip("/")

    def stream(self, req: CompletionRequest) -> Iterator[CompletionChunk]:
        payload = {
            "model": _resolve_model(req.model),
            "system_prompt": req.system_prompt,
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
            "messages": [
                {"role": m.role, "content": m.content} for m in req.messages
            ],
        }
        try:
            with requests.post(
                f"{self._base}/stream",
                json=payload,
                headers=tracing.inject_headers(),
                stream=True,
                timeout=(5, 120),
            ) as r:
                r.raise_for_status()
                for line in r.iter_lines(decode_unicode=True):
                    if not line:
                        continue
                    obj = json.loads(line)
                    if "error" in obj:
                        raise RuntimeError(obj["error"])
                    if obj.get("done"):
                        yield CompletionChunk(
                            finish_reason="stop",
                            input_tokens=obj.get("input_tokens"),
                            output_tokens=obj.get("output_tokens"),
                        )
                        return
                    yield CompletionChunk(text=obj.get("text", ""))
        except Exception:
            log.exception(
                "gateway stream failed (request_id=%s)", req.request_id
            )
            raise

    def embed(
        self, text: str, model: str = "default-embed", task_type=None, title=None
    ) -> EmbedResult:
        payload = {
            "text": text,
            "model": _resolve_model(model),
            # Pin the returned width to the pgvector column size.
            "output_dim": settings.ASSISTANT_EMBED_DIM,
        }
        if task_type:
            payload["task_type"] = task_type
            if title:
                payload["title"] = title
        r = requests.post(
            f"{self._base}/embed",
            json=payload,
            headers=tracing.inject_headers(),
            timeout=(5, 60),
        )
        r.raise_for_status()
        return EmbedResult(vector=r.json().get("vector", []))

    def list_models(self) -> list[str]:
        r = requests.get(
            f"{self._base}/models",
            headers=tracing.inject_headers(),
            timeout=(5, 30),
        )
        r.raise_for_status()
        return r.json().get("models", [])


def gateway_url() -> str:
    return getattr(
        settings, "ASSISTANT_LLM_GATEWAY_URL", "http://llm-gateway:8800"
    )
