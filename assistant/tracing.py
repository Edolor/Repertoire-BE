"""
OpenTelemetry tracing for the assistant, written in OpenInference terms so
Arize Phoenix shows each chat message as one trace: the request, each input
guard check, the classifier call, the query embedding, retrieval, the model
stream and the output guard. The llm-gateway continues the same trace from
the `traceparent` header the HTTP client sends it.

Tracing is on only when an OTLP/HTTP endpoint is configured
(OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, or OTEL_EXPORTER_OTLP_ENDPOINT with
/v1/traces appended). Without one, every span here is a no-op. With one,
spans leave through a batch processor on a background thread, one attempt
per batch with a short timeout, so a collector that is slow or down never
reaches a visitor's request.

ASSISTANT_TRACE_CONTENT decides how much text goes into spans:

  full      everything as typed (the default when DEBUG is on)
  redacted  visitor text and model output go through redact_pii and are
            capped at ASSISTANT_TRACE_MAX_CHARS; prompts become a length
            and a hash (the default otherwise)
  off       no free text at all: counts, scores, models and outcomes only

Retrieved passages are public site text, so they are exported whole unless
the mode is off.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Iterable, Iterator, Optional

from django.conf import settings
from openinference.semconv.resource import ResourceAttributes
from openinference.semconv.trace import (
    DocumentAttributes,
    EmbeddingAttributes,
    MessageAttributes,
    OpenInferenceSpanKindValues as Kind,
    SpanAttributes,
)
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.trace import Status, StatusCode

log = logging.getLogger("assistant.tracing")

CHAIN = Kind.CHAIN.value
LLM = Kind.LLM.value
EMBEDDING = Kind.EMBEDDING.value
RETRIEVER = Kind.RETRIEVER.value
GUARDRAIL = Kind.GUARDRAIL.value

DEFAULT_PROJECT = "site-assistant"
DEFAULT_SERVICE = "site-assistant-backend"
EXPORT_TIMEOUT_S = 3
# Longest text redacted mode will run through redact_pii. A whole answer
# fits (1024 output tokens is about 5,000 characters).
REDACT_LIMIT = 8000

_lock = threading.Lock()
_ready = False
_provider = None
_tracer: Optional[trace.Tracer] = None
_noop = trace.NoOpTracer()


# ---- setup ----------------------------------------------------------------


def traces_endpoint() -> str:
    """Where spans go, or "" when tracing is not configured."""
    explicit = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if explicit:
        return explicit
    base = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not base:
        return ""
    return base.rstrip("/") + "/v1/traces"


def configured() -> bool:
    if not getattr(settings, "ASSISTANT_TRACING", True):
        return False
    if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        return False
    return bool(traces_endpoint())


_last_warning = 0.0


def _warn(msg: str, *args) -> None:
    # A collector that is down fails every batch. One line a minute says so
    # without burying the rest of the log.
    global _last_warning
    now = time.monotonic()
    if now - _last_warning >= 60:
        _last_warning = now
        log.warning(msg, *args)


def _build_exporter(endpoint: str):
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter,
    )
    from opentelemetry.sdk.trace.export import SpanExportResult

    class OneShotExporter(OTLPSpanExporter):
        """The stock exporter retries a 5xx with backoff for about a
        minute, holding the export thread and, on shutdown, the worker.
        Here a batch gets one attempt and is dropped if that fails."""

        def export(self, spans):
            if self._shutdown:
                return SpanExportResult.FAILURE
            try:
                resp = self._export(self._serialize_spans(spans))
            except Exception as exc:
                _warn("trace export to %s failed: %s", self._endpoint, exc)
                return SpanExportResult.FAILURE
            if resp.ok:
                return SpanExportResult.SUCCESS
            _warn(
                "trace export to %s got HTTP %s", self._endpoint, resp.status_code
            )
            return SpanExportResult.FAILURE

    return OneShotExporter(endpoint=endpoint, timeout=EXPORT_TIMEOUT_S)


def _resource():
    from opentelemetry.sdk.resources import Resource

    return Resource.create(
        {
            "service.name": os.environ.get("OTEL_SERVICE_NAME") or DEFAULT_SERVICE,
            ResourceAttributes.PROJECT_NAME: getattr(
                settings, "ASSISTANT_TRACE_PROJECT", ""
            )
            or DEFAULT_PROJECT,
        }
    )


def _init() -> None:
    global _ready, _provider, _tracer
    with _lock:
        if _ready:
            return
        _ready = True
        if not configured():
            return
        endpoint = traces_endpoint()
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            provider = TracerProvider(resource=_resource())
            provider.add_span_processor(
                BatchSpanProcessor(
                    _build_exporter(endpoint),
                    max_queue_size=2048,
                    schedule_delay_millis=1000,
                    max_export_batch_size=256,
                    export_timeout_millis=EXPORT_TIMEOUT_S * 1000,
                )
            )
        except Exception:
            log.exception("tracing setup failed; carrying on without it")
            return
        _provider = provider
        _tracer = provider.get_tracer("assistant")
        log.info("assistant tracing on, exporting to %s", endpoint)


def tracer() -> trace.Tracer:
    if not _ready:
        _init()
    return _tracer or _noop


def active() -> bool:
    """True when spans are being recorded. The helpers below check it so
    that with tracing off no text is redacted or hashed for nothing."""
    return tracer() is not _noop


def install(processor) -> None:
    """Test hook: trace through `processor` whatever the environment says."""
    global _ready, _provider, _tracer
    from opentelemetry.sdk.trace import TracerProvider

    reset()
    provider = TracerProvider(resource=_resource())
    provider.add_span_processor(processor)
    with _lock:
        _provider, _tracer, _ready = provider, provider.get_tracer("assistant"), True


def reset() -> None:
    """Test hook: drop the provider so the next span sets up afresh."""
    global _ready, _provider, _tracer
    with _lock:
        provider, _provider, _tracer, _ready = _provider, None, None, False
    if provider is not None:
        provider.shutdown()


def force_flush() -> None:
    if _provider is not None:
        _provider.force_flush()


# ---- what text may be exported ---------------------------------------------


def content_mode() -> str:
    mode = (getattr(settings, "ASSISTANT_TRACE_CONTENT", "") or "").strip().lower()
    if not mode:
        return "full" if settings.DEBUG else "redacted"
    # A typo should fail closed, not open.
    return mode if mode in ("full", "redacted", "off") else "redacted"


def private_text(text: Optional[str]) -> Optional[str]:
    """Visitor text or model output, as the content mode allows."""
    if text is None or not active():
        return None
    mode = content_mode()
    if mode == "full":
        return text
    if mode == "off":
        return None
    if len(text) > REDACT_LIMIT:
        # The PII patterns backtrack badly on long unbroken text, and the
        # length check refuses anything this size anyway. Cutting first
        # instead could split an address so the pattern no longer sees it.
        return f"[{len(text)} chars, too long to redact]"
    from .guardrails import redact_pii

    clean = redact_pii(text).sanitized or ""
    cap = getattr(settings, "ASSISTANT_TRACE_MAX_CHARS", 500)
    if len(clean) > cap:
        return f"{clean[:cap]}... [{len(clean)} chars]"
    return clean


def prompt_text(text: Optional[str]) -> Optional[str]:
    """Instructions we wrote. Redacted mode keeps only enough to tell two
    prompts apart, since the system prompt carries the visitor's context."""
    if text is None or not active():
        return None
    mode = content_mode()
    if mode == "full":
        return text
    if mode == "off":
        return None
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
    return f"[{len(text)} chars, sha256 {digest}]"


def public_text(text: Optional[str]) -> Optional[str]:
    """Site text anyone can read already."""
    if text is None or not active() or content_mode() == "off":
        return None
    return text


# ---- span helpers -------------------------------------------------------------


def set_attrs(span, attrs: dict) -> None:
    """None values are skipped, so a helper can pass whatever the content
    mode returned. Never raises: tracing must not break a request."""
    if not span.is_recording():
        return
    for key, value in attrs.items():
        if value is None:
            continue
        try:
            span.set_attribute(key, value)
        except Exception:
            log.debug("could not set span attribute %s", key, exc_info=True)


def start(name: str, kind: str, attrs: Optional[dict] = None):
    """A span the caller ends, for work that outlives one `with` block."""
    span = tracer().start_span(name)
    set_attrs(span, {SpanAttributes.OPENINFERENCE_SPAN_KIND: kind, **(attrs or {})})
    return span


@contextmanager
def span(name: str, kind: str, attrs: Optional[dict] = None):
    s = start(name, kind, attrs)
    with trace.use_span(s, end_on_exit=True):
        yield s


def use(s):
    """Make `s` current without ending it on the way out."""
    return trace.use_span(s, end_on_exit=False)


def end(s) -> None:
    if s.is_recording():
        s.end()


def error(s, exc: Optional[BaseException] = None, description: str = "") -> None:
    if not s.is_recording():
        return
    if exc is not None:
        s.record_exception(exc)
        description = description or type(exc).__name__
    s.set_status(Status(StatusCode.ERROR, description))


def set_input(s, value: Optional[str]) -> None:
    if value is not None:
        set_attrs(
            s,
            {
                SpanAttributes.INPUT_VALUE: value,
                SpanAttributes.INPUT_MIME_TYPE: "text/plain",
            },
        )


def set_output(s, value: Optional[str]) -> None:
    if value is not None:
        set_attrs(
            s,
            {
                SpanAttributes.OUTPUT_VALUE: value,
                SpanAttributes.OUTPUT_MIME_TYPE: "text/plain",
            },
        )


def set_session(s, session_id: str) -> None:
    set_attrs(s, {SpanAttributes.SESSION_ID: session_id})


def guard_result(s, result) -> None:
    """Record a GuardrailResult on its span."""
    set_attrs(
        s,
        {
            "assistant.guard.passed": bool(result.allowed),
            "assistant.guard.reason": result.reason,
        },
    )


def llm_request(
    s, *, model: str, system: Optional[str], messages, params: dict
) -> None:
    """The model call's inputs: OpenInference input messages and settings."""
    if not s.is_recording():
        return
    attrs = {
        SpanAttributes.LLM_MODEL_NAME: model,
        SpanAttributes.LLM_INVOCATION_PARAMETERS: json.dumps(params),
    }
    provider = _provider_name()
    if provider:
        attrs[SpanAttributes.LLM_PROVIDER] = provider
    turns = []
    if system is not None:
        turns.append(("system", prompt_text(system)))
    for m in messages:
        role = "assistant" if m.role == "model" else m.role
        turns.append((role, private_text(m.content)))
    prefix = SpanAttributes.LLM_INPUT_MESSAGES
    for i, (role, content) in enumerate(turns):
        attrs[f"{prefix}.{i}.{MessageAttributes.MESSAGE_ROLE}"] = role
        attrs[f"{prefix}.{i}.{MessageAttributes.MESSAGE_CONTENT}"] = content
    set_attrs(s, attrs)


def llm_response(
    s, *, text: Optional[str], input_tokens=None, output_tokens=None
) -> None:
    if not s.is_recording():
        return
    out = private_text(text) if text is not None else None
    prefix = SpanAttributes.LLM_OUTPUT_MESSAGES
    attrs = {
        f"{prefix}.0.{MessageAttributes.MESSAGE_ROLE}": "assistant",
        f"{prefix}.0.{MessageAttributes.MESSAGE_CONTENT}": out,
        SpanAttributes.LLM_TOKEN_COUNT_PROMPT: input_tokens or None,
        SpanAttributes.LLM_TOKEN_COUNT_COMPLETION: output_tokens or None,
    }
    if input_tokens or output_tokens:
        total = (input_tokens or 0) + (output_tokens or 0)
        attrs[SpanAttributes.LLM_TOKEN_COUNT_TOTAL] = total
    set_attrs(s, attrs)
    set_output(s, out)


def embedding(s, *, model: str, text: str) -> None:
    if not s.is_recording():
        return
    prefix = f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0"
    set_attrs(
        s,
        {
            SpanAttributes.EMBEDDING_MODEL_NAME: model,
            f"{prefix}.{EmbeddingAttributes.EMBEDDING_TEXT}": private_text(text),
        },
    )


def documents(s, items) -> None:
    """Retrieved passages, best first: url, title, fused score."""
    if not s.is_recording():
        return
    prefix = SpanAttributes.RETRIEVAL_DOCUMENTS
    attrs = {}
    for i, r in enumerate(items):
        p = f"{prefix}.{i}"
        attrs[f"{p}.{DocumentAttributes.DOCUMENT_ID}"] = r.source_url
        attrs[f"{p}.{DocumentAttributes.DOCUMENT_URL}"] = r.source_url
        attrs[f"{p}.{DocumentAttributes.DOCUMENT_NAME}"] = r.title
        attrs[f"{p}.{DocumentAttributes.DOCUMENT_SCORE}"] = float(r.score)
        attrs[f"{p}.{DocumentAttributes.DOCUMENT_CONTENT}"] = public_text(r.chunk)
        attrs[f"{p}.{DocumentAttributes.DOCUMENT_METADATA}"] = json.dumps(
            {
                "url": r.source_url,
                "title": r.title,
                "distance": round(float(r.distance), 6),
            }
        )
    attrs["assistant.retrieval.count"] = len(items)
    set_attrs(s, attrs)


def _provider_name() -> str:
    mode = (getattr(settings, "ASSISTANT_LLM", "") or "").lower()
    if mode == "fake":
        return ""
    return {"gemini": "google"}.get(settings.ASSISTANT_PROVIDER, settings.ASSISTANT_PROVIDER)


def inject_headers(headers: Optional[dict] = None) -> dict:
    """W3C traceparent for the current span, for a call to the gateway."""
    headers = dict(headers or {})
    try:
        propagate.inject(headers)
    except Exception:
        log.debug("could not inject trace headers", exc_info=True)
    return headers


def iterate_in(s, iterable: Iterable) -> Iterator:
    """Yield from `iterable` with `s` current while each item is produced,
    and only then. Holding a context across a yield would leave it attached
    while the caller does unrelated work."""
    it = iter(iterable)
    try:
        while True:
            token = otel_context.attach(trace.set_span_in_context(s))
            try:
                item = next(it)
            except StopIteration:
                return
            finally:
                otel_context.detach(token)
            yield item
    finally:
        close = getattr(it, "close", None)
        if close is not None:
            close()


class TracedStream:
    """A streaming response body that keeps `root` current while it runs
    and ends `root` when the body finishes, fails or is closed, including
    a body Django closes before reading it."""

    def __init__(self, body: Iterable, root):
        self._body = iter(body)
        self._root = root

    def __iter__(self):
        return self

    def __next__(self):
        token = otel_context.attach(trace.set_span_in_context(self._root))
        try:
            return next(self._body)
        except StopIteration:
            self._finish()
            raise
        except BaseException as exc:
            error(self._root, exc)
            self._finish()
            raise
        finally:
            otel_context.detach(token)

    def close(self):
        token = otel_context.attach(trace.set_span_in_context(self._root))
        try:
            close = getattr(self._body, "close", None)
            if close is not None:
                close()
        finally:
            otel_context.detach(token)
            self._finish()

    def _finish(self):
        end(self._root)
