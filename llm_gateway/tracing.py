"""
Gateway side of the assistant's traces.

The backend sends a W3C `traceparent` header with every call, so the spans
here sit under the backend span that made the call (the classifier, the
query embedding or the answer) in the same Phoenix trace.

Same switch as the backend: on only when OTEL_EXPORTER_OTLP_ENDPOINT or
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set (OTLP over HTTP), one export
attempt per batch on a background thread, failures logged at most once a
minute. Spans carry model names, settings, token counts and timings. Text
goes in only when ASSISTANT_TRACE_CONTENT=full: this process has no
redactor, and by the time text reaches it the backend has already traced
it under its own content rules.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager

from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

log = logging.getLogger("llm-gateway.tracing")

EXPORT_TIMEOUT_S = 3

_tracer: trace.Tracer = trace.NoOpTracer()
_last_warning = 0.0


def _endpoint() -> str:
    explicit = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if explicit:
        return explicit
    base = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    return base.rstrip("/") + "/v1/traces" if base else ""


def capture_content() -> bool:
    return os.environ.get("ASSISTANT_TRACE_CONTENT", "").strip().lower() == "full"


def _warn(msg: str, *args) -> None:
    global _last_warning
    now = time.monotonic()
    if now - _last_warning >= 60:
        _last_warning = now
        log.warning(msg, *args)


def setup() -> None:
    """Called once at startup. Leaves the no-op tracer in place when
    tracing is not configured or cannot be set up."""
    global _tracer
    endpoint = _endpoint()
    if not endpoint or os.environ.get("ASSISTANT_TRACING", "true") != "true":
        return
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            SpanExportResult,
        )

        class OneShotExporter(OTLPSpanExporter):
            # The stock exporter backs off for about a minute on a 5xx.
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
                    "trace export to %s got HTTP %s",
                    self._endpoint,
                    resp.status_code,
                )
                return SpanExportResult.FAILURE

        provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": os.environ.get("OTEL_SERVICE_NAME")
                    or "site-assistant-gateway",
                    "openinference.project.name": os.environ.get(
                        "ASSISTANT_TRACE_PROJECT", ""
                    )
                    or "site-assistant",
                }
            )
        )
        provider.add_span_processor(
            BatchSpanProcessor(
                OneShotExporter(endpoint=endpoint, timeout=EXPORT_TIMEOUT_S),
                schedule_delay_millis=1000,
                export_timeout_millis=EXPORT_TIMEOUT_S * 1000,
            )
        )
    except Exception:
        log.exception("tracing setup failed; carrying on without it")
        return
    _tracer = provider.get_tracer("llm-gateway")
    log.info("tracing on, exporting to %s", endpoint)


@contextmanager
def server_span(name: str, kind: str, headers):
    """A span for one request, continuing the caller's trace if the
    headers carry one."""
    try:
        parent = propagate.extract(headers)
    except Exception:
        parent = None
    with _tracer.start_as_current_span(
        name, context=parent, kind=SpanKind.SERVER
    ) as span:
        set_attrs(span, {"openinference.span.kind": kind})
        yield span


def set_attrs(span, attrs: dict) -> None:
    if not span.is_recording():
        return
    for key, value in attrs.items():
        if value is None:
            continue
        try:
            span.set_attribute(key, value)
        except Exception:
            pass


def failed(span, exc: BaseException) -> None:
    if span.is_recording():
        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, type(exc).__name__))


def current():
    return trace.get_current_span()
