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
"""

from __future__ import annotations

import json
import logging
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from google import genai
from google.genai import types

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
            if not _client:
                return self._json(503, {"error": "no api key"})
            try:
                names = []
                for m in _client.models.list():
                    names.append(getattr(m, "name", None) or str(m))
                return self._json(200, {"models": names})
            except Exception as exc:
                log.exception("models failed")
                return self._json(502, {"error": str(exc)})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        if not _client:
            return self._json(503, {"error": "no api key"})
        try:
            body = self._read_body()
        except Exception:
            return self._json(400, {"error": "bad json"})

        if self.path == "/embed":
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
                return self._json(200, {"vector": vec})
            except Exception as exc:
                log.exception("embed failed")
                return self._json(502, {"error": str(exc)})

        if self.path == "/stream":
            return self._stream(body)

        return self._json(404, {"error": "not found"})

    def _stream(self, body: dict):
        contents = [
            {"role": m["role"], "parts": [{"text": m["content"]}]}
            for m in body.get("messages", [])
        ]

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
            return self._json(502, {"error": str(exc)})

        self._begin_ndjson()
        last = None
        try:
            chunk = first
            while chunk is not _SENTINEL:
                last = chunk
                text = getattr(chunk, "text", "") or ""
                if text:
                    self._chunk({"text": text})
                chunk = next(it, _SENTINEL)
            usage = getattr(last, "usage_metadata", None) if last else None
            self._chunk(
                {
                    "done": True,
                    "input_tokens": getattr(
                        usage, "prompt_token_count", None
                    ),
                    "output_tokens": getattr(
                        usage, "candidates_token_count", None
                    ),
                }
            )
            self._end_chunked()
        except Exception as exc:
            log.exception("stream failed mid-flight")
            try:
                self._chunk({"error": str(exc)})
                self._end_chunked()
            except Exception:
                pass


def main():
    log.info(
        "llm-gateway on :%s (api key %s)",
        PORT,
        "set" if API_KEY else "MISSING",
    )
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
