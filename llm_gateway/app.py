"""
Isolated LLM gateway.

Why this exists: the Google GenAI SDK requires google-auth>=2, which is
incompatible with django-googledrive-storage's pinned google-auth==1.35
in the Django image (it powers About/Projects banner media). Rather than
risk that media by upgrading, the SDK is quarantined here, in its own
image with its own dependency closure. Django talks to this over the
internal docker network only (compose `expose`, never `ports`): no public
origin, no CSP surface, no new browser-reachable endpoint.

Stdlib HTTP only (zero web-framework deps). Private wire format:

  GET  /health  -> {"ok": true}
  GET  /models  -> {"models": [...]}
  POST /embed   {"text","model"} -> {"vector":[...]}
                optional "output_dim", and "task_type" (RETRIEVAL_DOCUMENT,
                RETRIEVAL_QUERY, ...) with "title" for documents
  POST /stream  {"messages","system_prompt","temperature","max_tokens",
                 "model"} -> NDJSON: {"text":...} lines, then
                 {"done":true,"input_tokens":N,"output_tokens":M};
                 on failure a single {"error":"..."} line.

/models, /embed and /stream each get a span when tracing is configured
(see tracing.py), joined to the backend's trace through `traceparent`.
"""

from __future__ import annotations

import json
import logging
import os
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from google import genai
from google.genai import types
from opentelemetry.trace import Status, StatusCode

import tracing

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("llm-gateway")

API_KEY = os.environ.get("GOOGLE_API_KEY", "")
PORT = int(os.environ.get("GATEWAY_PORT", "8800"))
RETRIES = int(os.environ.get("GATEWAY_RETRIES", "3"))
_client = genai.Client(api_key=API_KEY) if API_KEY else None


def _is_transient(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 500, 503):
        return True
    s = str(exc).upper()
    return "UNAVAILABLE" in s or "RESOURCE_EXHAUSTED" in s or "503" in s


def _with_retry(make):
    """Call make() (which returns a value or a fresh stream iterator),
    retrying transient 429/503 with exponential backoff. The cheap model
    tier 503s under demand spikes; this smooths the common case. Only
    safe before any bytes are sent to the client."""
    delay = 0.6
    for attempt in range(RETRIES + 1):
        try:
            return make()
        except Exception as exc:
            if attempt >= RETRIES or not _is_transient(exc):
                raise
            tracing.current().add_event(
                "retry",
                {"attempt": attempt + 1, "error": type(exc).__name__, "delay_s": delay},
            )
            log.warning(
                "transient %s; retry %d/%d in %.1fs",
                type(exc).__name__,
                attempt + 1,
                RETRIES,
                delay,
            )
            time.sleep(delay)
            delay *= 2


def _gen_config(body: dict) -> "types.GenerateContentConfig":
    cfg = types.GenerateContentConfig(
        temperature=float(body.get("temperature", 0.4)),
        max_output_tokens=int(body.get("max_tokens", 1024)),
    )
    if body.get("system_prompt"):
        cfg.system_instruction = body["system_prompt"]
    return cfg


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet default access log
        log.info("%s - %s", self.address_string(), fmt % args)

    def send_response(self, code, message=None):
        self._status = code
        super().send_response(code, message)

    @contextmanager
    def _span(self, name: str, kind: str):
        self._status = None
        with tracing.server_span(name, kind, self.headers) as span:
            tracing.set_attrs(span, {"http.route": self.path})
            yield span
            tracing.set_attrs(span, {"http.status_code": self._status})
            if self._status and self._status >= 500:
                span.set_status(Status(StatusCode.ERROR, f"HTTP {self._status}"))

    # -- helpers ----------------------------------------------------------
    def _json(self, code: int, obj: dict):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self) -> dict:
        n = int(self.headers.get("Content-Length", 0) or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n) or b"{}")

    def _begin_ndjson(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

    def _chunk(self, obj: dict):
        line = (json.dumps(obj) + "\n").encode()
        self.wfile.write(f"{len(line):X}\r\n".encode())
        self.wfile.write(line)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    def _end_chunked(self):
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    # -- routes -----------------------------------------------------------
    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"ok": True, "configured": bool(_client)})
        if self.path == "/models":
            with self._span("gateway.models", "CHAIN") as span:
                return self._models(span)
        return self._json(404, {"error": "not found"})

    def _models(self, span):
        if not _client:
            return self._json(503, {"error": "no api key"})
        try:
            names = []
            for m in _client.models.list():
                names.append(getattr(m, "name", None) or str(m))
            tracing.set_attrs(span, {"gateway.models.count": len(names)})
            return self._json(200, {"models": names})
        except Exception as exc:
            log.exception("models failed")
            tracing.failed(span, exc)
            return self._json(502, {"error": str(exc)})

    def do_POST(self):
        route = {
            "/embed": ("gateway.embed", "EMBEDDING"),
            "/stream": ("gateway.stream", "LLM"),
        }.get(self.path)
        if route is None:
            return self._json(404, {"error": "not found"})
        with self._span(*route) as span:
            return self._post(span)

    def _post(self, span):
        if not _client:
            return self._json(503, {"error": "no api key"})
        try:
            body = self._read_body()
        except Exception:
            return self._json(400, {"error": "bad json"})

        if self.path == "/embed":
            tracing.set_attrs(
                span,
                {
                    "embedding.model_name": body.get("model"),
                    "gateway.embed.task_type": body.get("task_type"),
                    "embedding.embeddings.0.embedding.text": body.get("text")
                    if tracing.capture_content()
                    else None,
                },
            )
            try:
                kw = {"model": body["model"], "contents": body["text"]}
                # gemini-embedding-001 is Matryoshka: request the exact
                # width the pgvector column expects (Django passes it).
                # Native width is 3072, which a pgvector HNSW index cannot
                # hold (2000 dim cap); 768 keeps the index valid.
                cfg = {}
                out_dim = body.get("output_dim")
                if out_dim:
                    cfg["output_dimensionality"] = int(out_dim)
                # Documents and queries embed differently when the model is
                # told which is which. Both fields are optional, so older
                # callers get exactly what they got before.
                if body.get("task_type"):
                    cfg["task_type"] = str(body["task_type"])
                    if body.get("title") and cfg["task_type"] == "RETRIEVAL_DOCUMENT":
                        cfg["title"] = str(body["title"])
                if cfg:
                    kw["config"] = types.EmbedContentConfig(**cfg)
                res = _with_retry(lambda: _client.models.embed_content(**kw))
                embs = getattr(res, "embeddings", None)
                vec = (
                    list(embs[0].values)
                    if embs
                    else list(res.embedding.values)
                )
                tracing.set_attrs(span, {"assistant.embedding.dimensions": len(vec)})
                return self._json(200, {"vector": vec})
            except Exception as exc:
                log.exception("embed failed")
                tracing.failed(span, exc)
                return self._json(502, {"error": str(exc)})

        return self._stream(body, span)

    def _stream(self, body: dict, span):
        contents = [
            {"role": m["role"], "parts": [{"text": m["content"]}]}
            for m in body.get("messages", [])
        ]
        _trace_request(span, body)
        t0 = time.monotonic()

        _SENTINEL = object()

        def start():
            # Materialize the first chunk INSIDE the retry: the cheap tier
            # 503s on the first token under demand. Retrying recreates the
            # whole stream. We only retry while no bytes have been sent.
            it = iter(
                _client.models.generate_content_stream(
                    model=body["model"],
                    contents=contents,
                    config=_gen_config(body),
                )
            )
            first = next(it, _SENTINEL)
            return it, first

        try:
            it, first = _with_retry(start)
        except Exception as exc:
            # Nothing sent yet: a clean JSON error the client maps to a
            # graceful refusal, not a half-open stream.
            log.exception("stream init failed")
            tracing.failed(span, exc)
            return self._json(502, {"error": str(exc)})

        # The first chunk is already in hand once start() returns.
        ttft = int((time.monotonic() - t0) * 1000)
        span.add_event("first_token", {"gateway.ttft_ms": ttft})
        tracing.set_attrs(span, {"gateway.ttft_ms": ttft})

        self._begin_ndjson()
        last = None
        out = []
        try:
            chunk = first
            while chunk is not _SENTINEL:
                last = chunk
                text = getattr(chunk, "text", "") or ""
                if text:
                    out.append(text)
                    self._chunk({"text": text})
                chunk = next(it, _SENTINEL)
            usage = getattr(last, "usage_metadata", None) if last else None
            in_tok = getattr(usage, "prompt_token_count", None)
            out_tok = getattr(usage, "candidates_token_count", None)
            self._chunk(
                {
                    "done": True,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                }
            )
            self._end_chunked()
            _trace_response(span, "".join(out), in_tok, out_tok)
        except Exception as exc:
            log.exception("stream failed mid-flight")
            tracing.failed(span, exc)
            try:
                self._chunk({"error": str(exc)})
                self._end_chunked()
            except Exception:
                pass


def _trace_request(span, body: dict) -> None:
    attrs = {
        "llm.model_name": body.get("model"),
        "llm.provider": "google",
        "llm.invocation_parameters": json.dumps(
            {
                "temperature": body.get("temperature"),
                "max_tokens": body.get("max_tokens"),
            }
        ),
        "gateway.messages.count": len(body.get("messages", [])),
    }
    if tracing.capture_content():
        turns = []
        if body.get("system_prompt"):
            turns.append(("system", body["system_prompt"]))
        for m in body.get("messages", []):
            role = "assistant" if m.get("role") == "model" else m.get("role")
            turns.append((role, m.get("content")))
        for i, (role, content) in enumerate(turns):
            attrs[f"llm.input_messages.{i}.message.role"] = role
            attrs[f"llm.input_messages.{i}.message.content"] = content
    tracing.set_attrs(span, attrs)


def _trace_response(span, text: str, in_tok, out_tok) -> None:
    attrs = {
        "llm.token_count.prompt": in_tok,
        "llm.token_count.completion": out_tok,
        "llm.output_messages.0.message.role": "assistant",
    }
    if in_tok is not None or out_tok is not None:
        attrs["llm.token_count.total"] = (in_tok or 0) + (out_tok or 0)
    if tracing.capture_content():
        attrs["llm.output_messages.0.message.content"] = text
        attrs["output.value"] = text
    tracing.set_attrs(span, attrs)


def main():
    tracing.setup()
    log.info(
        "llm-gateway on :%s (api key %s)",
        PORT,
        "set" if API_KEY else "MISSING",
    )
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
