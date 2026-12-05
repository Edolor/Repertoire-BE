"""
Streaming chat endpoint.

Plain Django view (not DRF): DRF's Response does not stream, and a sync
generator + StreamingHttpResponse is the right-sized tool under gunicorn
gthread workers at portfolio traffic. SSE frame contract (one JSON object
per `data:` line):

Before any stream starts, a JSON 503 {"error": "assistant_unavailable"}
means no model is configured or the gateway cannot be reached, and
{"error": "assistant_paused"} means the kill switch or the daily budget.

  {"conversationId": "..."}      always first
  {"notice": "redacted: email"}  optional, before the answer
  {"sources": [{"title": "...", "url": "..."}]}
                                 optional, before the answer
  {"stage": "generating"}        the model is about to answer
  {"text": "partial"}            zero or more
  {"refusal": "reason"}          terminal, replaces/aborts the answer
  {"error": "..."}               terminal, never leaks internals
  {"done": true}                 always last on success

`sources` lists the pages the answer was grounded on, in retrieval order:
at most four, one per URL, and only https links on aghoghomena.com,
www.aghoghomena.com or room.aghoghomena.com, so text planted in indexed
content can never put a foreign link in front of a visitor. The frame is
left out when nothing qualifies, and a refused message never has one.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import F
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import ratelimit
from .guardrails import (
    redact_pii,
    screen_input,
    SITE_HOSTS,
    hosts_in,
    links_allowed,
    screen_output_chunk,
)
from .llm import (
    CompletionRequest,
    Message as LLMMessage,
    get_llm_client,
    llm_configured,
)
from .models import Conversation, Message
from .prompts import NO_CONTEXT, SYSTEM_PROMPT
from .retrieval import Retrieved, build_context, clean_title, retrieve

log = logging.getLogger("assistant")

SOURCE_HOSTS = {
    "aghoghomena.com",
    "www.aghoghomena.com",
    "room.aghoghomena.com",
}
MAX_SOURCES = 4


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def _get_conversation(conv_id, visitor_id: str) -> Conversation:
    if conv_id:
        try:
            return Conversation.objects.get(id=conv_id)
        except (Conversation.DoesNotExist, ValidationError, ValueError, TypeError):
            pass
    return Conversation.objects.create(visitor_id=visitor_id[:128])


def _history(conv: Conversation) -> list[LLMMessage]:
    turns = list(
        conv.messages.filter(blocked_reason="")
        .order_by("-created_at")[: settings.ASSISTANT_HISTORY_TURNS]
    )
    turns.reverse()
    # Whole question and answer pairs only. A question whose answer failed
    # or was cut off, or an answer whose question fell outside the window,
    # is left out, so the turns start with the user and alternate.
    history: list[LLMMessage] = []
    for question, answer in zip(turns, turns[1:]):
        if question.role == "user" and answer.role == "model":
            history.append(LLMMessage(role="user", content=question.content))
            history.append(LLMMessage(role="model", content=answer.content))
    return history


def _sources(items: list[Retrieved]) -> list[dict]:
    """Links for the UI to show under the answer, best match first."""
    out: list[dict] = []
    seen: set[str] = set()
    for r in items:
        url = (r.source_url or "").strip()
        if url in seen:
            continue
        try:
            parts = urlparse(url)
        except ValueError:
            continue
        # The whole netloc must be one of our hosts: no port, no user info.
        if parts.scheme != "https" or parts.netloc.lower() not in SOURCE_HOSTS:
            continue
        seen.add(url)
        title = clean_title(r.title) or parts.path or "/"
        out.append({"title": title, "url": url})
        if len(out) == MAX_SOURCES:
            break
    return out


def _text(value) -> str:
    """A JSON string field as text Postgres can store, else ""."""
    if not isinstance(value, str):
        return ""
    value = value.replace("\x00", "")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return ""
    return value


@csrf_exempt
@require_POST
def message(request):
    if not settings.ASSISTANT_ENABLED or ratelimit.budget_exceeded():
        return JsonResponse({"error": "assistant_paused"}, status=503)
    if not llm_configured():
        return _unavailable()
    # JSON only. A form or text/plain post is a "simple" cross-site request
    # that CORS does not stop, so another page could spend a visitor's quota.
    if request.content_type != "application/json":
        return JsonResponse({"error": "unsupported_media_type"}, status=415)

    ok, retry = ratelimit.check(request)
    if not ok:
        return JsonResponse(
            {"error": "rate_limited", "retryAfter": retry}, status=429
        )

    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        return JsonResponse({"error": "bad_request"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "bad_request"}, status=400)

    user_text = _text(body.get("message")).strip()
    conv_id = body.get("conversationId")
    visitor_id = _text(body.get("visitorId"))[:128]
    if not user_text:
        return JsonResponse({"error": "bad_request"}, status=400)

    request_id = uuid.uuid4().hex
    screen = screen_input(user_text)

    if not screen.allowed:
        conv = _get_conversation(conv_id, visitor_id)
        # Store what was blocked for tuning, with personal details masked.
        Message.objects.create(
            conversation=conv,
            role="user",
            content=redact_pii(
                user_text[: settings.ASSISTANT_MAX_INPUT_CHARS]
            ).sanitized,
            blocked_reason=(screen.reason or "blocked")[:64],
        )

        def blocked_stream():
            yield _sse({"conversationId": str(conv.id)})
            yield _sse({"refusal": screen.reason})
            yield _sse({"done": True})

        return _stream_response(blocked_stream())

    clean = screen.sanitized or user_text
    try:
        items = retrieve(clean)
    except Exception:
        # Embedding goes through the gateway too, so this is where a
        # gateway that is down or has no key shows up.
        log.exception("assistant retrieval failed (request_id=%s)", request_id)
        return _unavailable()

    conv = _get_conversation(conv_id, visitor_id)
    # Earlier turns only: the current question is appended to the request
    # below, so reading history after saving it would send it twice.
    history = _history(conv)
    Message.objects.create(conversation=conv, role="user", content=clean)

    context = build_context(items) or NO_CONTEXT
    system_prompt = SYSTEM_PROMPT.format(context=context)
    sources = _sources(items)
    link_hosts = SITE_HOSTS | hosts_in(context)

    def event_stream():
        t0 = time.monotonic()
        yield _sse({"conversationId": str(conv.id)})
        if screen.notice:
            yield _sse({"notice": screen.notice})
        if sources:
            yield _sse({"sources": sources})

        full = ""
        aborted = False
        in_tok = out_tok = 0
        try:
            client = get_llm_client()
            # Truthful stage marker: rate-limit + guardrails + retrieval
            # are done; the model is about to generate. The UI animates
            # the wait before this on real signals, not theater.
            yield _sse({"stage": "generating"})
            req = CompletionRequest(
                messages=history + [LLMMessage(role="user", content=clean)],
                model="default-chat",
                system_prompt=system_prompt,
                temperature=0.4,
                max_tokens=settings.ASSISTANT_MAX_OUTPUT_TOKENS,
                request_id=request_id,
                consumer="aghoghomena-site",
            )
            for chunk in client.stream(req):
                if chunk.input_tokens:
                    in_tok = chunk.input_tokens
                if chunk.output_tokens:
                    out_tok = chunk.output_tokens
                if not chunk.text:
                    continue
                candidate = full + chunk.text
                if not screen_output_chunk(candidate) or not links_allowed(
                    candidate, link_hosts
                ):
                    aborted = True
                    yield _sse({"refusal": "Response blocked."})
                    break
                full = candidate
                yield _sse({"text": chunk.text})

            if not aborted and not links_allowed(full, link_hosts, final=True):
                # A link that looked like the start of an allowed host and
                # ended the answer somewhere else.
                aborted = True
                yield _sse({"refusal": "Response blocked."})
            if aborted:
                reason = "aborted_mid_stream"
                Conversation.objects.filter(pk=conv.pk).update(
                    flagged_count=F("flagged_count") + 1
                )
            elif not full.strip():
                # Nothing came back (a provider safety stop, say). Kept out
                # of history, where an empty turn would be rejected.
                reason = "empty"
            else:
                reason = ""
            Message.objects.create(
                conversation=conv,
                role="model",
                content=full,
                blocked_reason=reason,
                input_tokens=in_tok or None,
                output_tokens=out_tok or None,
            )
            ratelimit.add_spend((in_tok or 0) + (out_tok or 0))
            yield _sse(
                {
                    "done": True,
                    "outputTokens": out_tok or None,
                    "inputTokens": in_tok or None,
                    "ms": int((time.monotonic() - t0) * 1000),
                }
            )
        except Exception:
            log.exception("assistant stream failed (request_id=%s)", request_id)
            Message.objects.create(
                conversation=conv,
                role="model",
                content=full,
                blocked_reason="error",
            )
            yield _sse({"error": "Something went wrong."})

    return _stream_response(event_stream())


def _unavailable() -> JsonResponse:
    return JsonResponse({"error": "assistant_unavailable"}, status=503)


def _stream_response(gen) -> StreamingHttpResponse:
    resp = StreamingHttpResponse(gen, content_type="text/event-stream")
    resp["Cache-Control"] = "no-cache"
    resp["X-Accel-Buffering"] = "no"  # disable nginx buffering for SSE
    return resp
