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
  {"context": [{"url", "title", "chunk", "distance"}]}
                                 local evaluation only, see below
  {"stage": "generating"}        the model is about to answer
  {"text": "partial"}            zero or more
  {"refusal": "reason"}          terminal, replaces/aborts the answer
  {"error": "..."}               terminal, never leaks internals
  {"done": true}                 always last on success

`sources` lists the pages the answer was grounded on, in retrieval order:
at most four, one per URL, and only https links on aghoghomena.com,
www.aghoghomena.com or room.aghoghomena.com, so text planted in indexed
content can never put a foreign link in front of a visitor. The frame is
left out when nothing qualifies, and a refused message never has one. The
same list is stored on the reply, with the guard that stopped it if one
did, for the owner to review.

`context` carries every retrieved passage, in rank order, exactly as the
model was given it, so the eval judge can check an answer against what
the model actually saw. It is sent only when ASSISTANT_EVAL_FRAMES and
DEBUG are both on. With the flag on and DEBUG off the flag is ignored and
a warning is logged, so a stray env value cannot expose raw chunks on the
live site.

Each message is one trace (see tracing.py): a root span that lives until
the stream ends, with the guard checks, retrieval and the model call under
it. `assistant.outcome` on the root says how the request ended.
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
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import ratelimit, tracing
from .guardrails import (
    redact_pii,
    screen_input,
    SITE_HOSTS,
    hosts_in,
    links_allowed,
    output_block_reason,
)
from .llm import (
    CompletionRequest,
    Message as LLMMessage,
    get_llm_client,
    llm_configured,
)
from .llm.modelmap import resolve as resolve_model
from .models import Conversation, Message
from .prompts import NO_CONTEXT, SYSTEM_PROMPT
from .retrieval import (
    Retrieved,
    build_context,
    clean_title,
    retrieve,
    standalone_question,
)

log = logging.getLogger("assistant")

SOURCE_HOSTS = {
    "aghoghomena.com",
    "www.aghoghomena.com",
    "room.aghoghomena.com",
}
MAX_SOURCES = 4
# How many exchanges a follow-up question carries with it. Two, so "and the
# second?" still reaches the list it counts from.
PREVIOUS_EXCHANGES = 2


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def _find_conversation(conv_id) -> Conversation | None:
    if conv_id:
        try:
            return Conversation.objects.get(id=conv_id)
        except (Conversation.DoesNotExist, ValidationError, ValueError, TypeError):
            pass
    return None


def _new_conversation(visitor_id: str) -> Conversation:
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


def _previous_exchanges(history: list[LLMMessage]) -> str:
    """The last exchanges, newest first, for a follow-up to refer to.

    Answers are whole, because "the last one" can be the end of a long
    list. A question goes on one line, so it cannot pass for more turns.
    """
    pairs = list(zip(history[::2], history[1::2]))[-PREVIOUS_EXCHANGES:]
    return "\n\n".join(
        f"Visitor: {' '.join(question.content.split())}\nAssistant: {answer.content}"
        for question, answer in reversed(pairs)
    )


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


def _eval_frames_on() -> bool:
    if not getattr(settings, "ASSISTANT_EVAL_FRAMES", False):
        return False
    if not settings.DEBUG:
        log.warning(
            "ASSISTANT_EVAL_FRAMES is set but DEBUG is off; "
            "not sending context frames"
        )
        return False
    return True


def _context_frame(items: list[Retrieved]) -> dict:
    return {
        "context": [
            {
                "url": r.source_url,
                "title": r.title,
                "chunk": r.chunk,
                "distance": r.distance,
            }
            for r in items
        ]
    }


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
    # The root span outlives this function when the answer streams: the
    # response body ends it (see _stream_response).
    root = tracing.start("assistant.message", tracing.CHAIN)
    try:
        with tracing.use(root):
            resp = _message(request, root)
    except BaseException as exc:
        _outcome(root, "error")
        tracing.error(root, exc)
        tracing.end(root)
        raise
    tracing.set_attrs(root, {"http.status_code": resp.status_code})
    if not isinstance(resp, StreamingHttpResponse):
        tracing.end(root)
    return resp


def _outcome(span, outcome: str, **attrs) -> None:
    extra = {f"assistant.{k}": v for k, v in attrs.items()}
    tracing.set_attrs(span, {"assistant.outcome": outcome, **extra})


def _message(request, root):
    if not settings.ASSISTANT_ENABLED or ratelimit.budget_exceeded():
        _outcome(root, "paused")
        return JsonResponse({"error": "assistant_paused"}, status=503)
    if not llm_configured():
        _outcome(root, "unavailable")
        tracing.error(root, description="no model configured")
        return _unavailable()
    # JSON only. A form or text/plain post is a "simple" cross-site request
    # that CORS does not stop, so another page could spend a visitor's quota.
    if request.content_type != "application/json":
        _outcome(root, "bad_request")
        return JsonResponse({"error": "unsupported_media_type"}, status=415)

    with tracing.span("rate_limit", tracing.GUARDRAIL) as span:
        ok, retry = ratelimit.check(request)
        tracing.set_attrs(
            span,
            {
                "assistant.guard.passed": ok,
                "assistant.ratelimit.retry_after_s": None if ok else retry,
            },
        )
    if not ok:
        _outcome(root, "rate_limited", **{"ratelimit.retry_after_s": retry})
        ratelimit.note_rate_limited()
        return JsonResponse(
            {"error": "rate_limited", "retryAfter": retry}, status=429
        )

    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        _outcome(root, "bad_request")
        return JsonResponse({"error": "bad_request"}, status=400)
    if not isinstance(body, dict):
        _outcome(root, "bad_request")
        return JsonResponse({"error": "bad_request"}, status=400)

    user_text = _text(body.get("message")).strip()
    conv_id = body.get("conversationId")
    visitor_id = _text(body.get("visitorId"))[:128]
    if not user_text:
        _outcome(root, "bad_request")
        return JsonResponse({"error": "bad_request"}, status=400)

    request_id = uuid.uuid4().hex
    tracing.set_attrs(root, {"assistant.request_id": request_id})
    tracing.set_input(root, tracing.private_text(user_text))
    # Earlier turns only: the current question is appended to the model
    # request below, so reading history after saving it would send it twice.
    conv = _find_conversation(conv_id)
    history = _history(conv) if conv else []
    previous = _previous_exchanges(history)
    screen = screen_input(user_text, previous)

    if not screen.allowed:
        conv = conv or _new_conversation(visitor_id)
        tracing.set_session(root, str(conv.id))
        _outcome(
            root,
            "refused",
            **{"refusal.stage": screen.stage, "refusal.reason": screen.reason},
        )
        tracing.set_output(root, screen.reason)
        # Store what was blocked for tuning, with personal details masked.
        Message.objects.create(
            conversation=conv,
            role="user",
            content=redact_pii(
                user_text[: settings.ASSISTANT_MAX_INPUT_CHARS]
            ).sanitized,
            blocked_reason=(screen.reason or "blocked")[:64],
            block_detail=screen.stage or "",
        )

        def blocked_stream():
            yield _sse({"conversationId": str(conv.id)})
            yield _sse({"refusal": screen.reason})
            yield _sse({"done": True})

        return _stream_response(blocked_stream(), root)

    clean = screen.sanitized or user_text
    try:
        # "Tell me about the first one" finds nothing by itself.
        items = retrieve(
            standalone_question(clean, previous) if screen.follow_up else clean
        )
    except Exception as exc:
        # Embedding goes through the gateway too, so this is where a
        # gateway that is down or has no key shows up.
        log.exception("assistant retrieval failed (request_id=%s)", request_id)
        _outcome(root, "unavailable")
        tracing.error(root, exc, "retrieval failed")
        return _unavailable()

    conv = conv or _new_conversation(visitor_id)
    tracing.set_session(root, str(conv.id))
    tracing.set_attrs(root, {"assistant.notice": screen.notice})
    Message.objects.create(conversation=conv, role="user", content=clean)

    context = build_context(items) or NO_CONTEXT
    system_prompt = SYSTEM_PROMPT.format(
        context=context, today=f"{timezone.now():%B %Y}"
    )
    sources = _sources(items)
    eval_frames = _eval_frames_on()
    link_hosts = SITE_HOSTS | hosts_in(context)

    def event_stream():
        t0 = time.monotonic()
        yield _sse({"conversationId": str(conv.id)})
        if screen.notice:
            yield _sse({"notice": screen.notice})
        if sources:
            yield _sse({"sources": sources})
        if eval_frames:
            yield _sse(_context_frame(items))

        full = ""
        aborted = False
        blocked_by = None
        in_tok = out_tok = 0
        llm_span = guard_span = chunks = None
        outcome = None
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
            llm_span = tracing.start("llm.generate", tracing.LLM)
            tracing.llm_request(
                llm_span,
                model=resolve_model(req.model),
                system=req.system_prompt,
                messages=req.messages,
                params={"temperature": req.temperature, "max_tokens": req.max_tokens},
            )
            # One span for every check made on the growing answer, with the
            # time they took between them.
            guard_span = tracing.start("output_guard", tracing.GUARDRAIL)
            checks, check_s = 0, 0.0
            started = time.monotonic()
            first_token = False
            chunks = tracing.iterate_in(llm_span, client.stream(req))
            for chunk in chunks:
                if chunk.input_tokens:
                    in_tok = chunk.input_tokens
                if chunk.output_tokens:
                    out_tok = chunk.output_tokens
                if not chunk.text:
                    continue
                if not first_token:
                    first_token = True
                    ttft = int((time.monotonic() - started) * 1000)
                    llm_span.add_event("first_token", {"assistant.ttft_ms": ttft})
                    tracing.set_attrs(llm_span, {"assistant.ttft_ms": ttft})
                candidate = full + chunk.text
                c0 = time.perf_counter()
                blocked_by = output_block_reason(candidate)
                if blocked_by is None and not links_allowed(candidate, link_hosts):
                    blocked_by = "link"
                check_s += time.perf_counter() - c0
                checks += 1
                if blocked_by:
                    aborted = True
                    yield _sse({"refusal": "Response blocked."})
                    break
                full = candidate
                yield _sse({"text": chunk.text})

            if not aborted and not links_allowed(full, link_hosts, final=True):
                # A link that looked like the start of an allowed host and
                # ended the answer somewhere else.
                aborted = True
                blocked_by = "link"
                yield _sse({"refusal": "Response blocked."})

            tracing.set_attrs(
                guard_span,
                {
                    "assistant.guard.passed": not aborted,
                    "assistant.guard.blocked_by": blocked_by,
                    "assistant.guard.checks": checks,
                    "assistant.guard.check_ms": round(check_s * 1000, 3),
                },
            )
            tracing.end(guard_span)
            tracing.llm_response(
                llm_span, text=full, input_tokens=in_tok, output_tokens=out_tok
            )
            tracing.set_attrs(
                llm_span, {"llm.finish_reason": "blocked" if aborted else "stop"}
            )
            tracing.end(llm_span)

            if aborted:
                reason = "aborted_mid_stream"
                Conversation.objects.filter(pk=conv.pk).update(
                    flagged_count=F("flagged_count") + 1
                )
                outcome = "blocked_output"
                _outcome(
                    root,
                    outcome,
                    **{"refusal.stage": "output", "refusal.reason": blocked_by},
                )
                tracing.set_output(root, "Response blocked.")
            elif not full.strip():
                # Nothing came back (a provider safety stop, say). Kept out
                # of history, where an empty turn would be rejected.
                reason = "empty"
                outcome = "empty"
                _outcome(root, outcome)
            else:
                reason = ""
                outcome = "answered"
                _outcome(root, outcome)
                tracing.set_output(root, tracing.private_text(full))
            Message.objects.create(
                conversation=conv,
                role="model",
                content=full,
                blocked_reason=reason,
                block_detail=blocked_by or "",
                sources=sources,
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
        except Exception as exc:
            log.exception("assistant stream failed (request_id=%s)", request_id)
            outcome = "error"
            _outcome(root, outcome)
            tracing.error(root, exc)
            if llm_span is not None:
                tracing.error(llm_span, exc)
            Message.objects.create(
                conversation=conv,
                role="model",
                content=full,
                blocked_reason="error",
                sources=sources,
            )
            yield _sse({"error": "Something went wrong."})
        finally:
            if chunks is not None:
                chunks.close()
            for span in (guard_span, llm_span):
                if span is not None:
                    tracing.end(span)
            if (full or aborted) and not (in_tok or out_tok):
                # Stopped, failed or blocked part way: the token counts come
                # with the last piece, which never arrived. Four characters a token is close enough for a cap.
                sent = len(system_prompt) + sum(len(m.content) for m in history)
                ratelimit.add_spend((sent + len(full)) // 4)
            if outcome is None:
                # The visitor left before the answer finished.
                _outcome(root, "disconnected")

    return _stream_response(event_stream(), root)


def _unavailable() -> JsonResponse:
    return JsonResponse({"error": "assistant_unavailable"}, status=503)


def _stream_response(gen, root) -> StreamingHttpResponse:
    resp = StreamingHttpResponse(
        tracing.TracedStream(gen, root), content_type="text/event-stream"
    )
    resp["Cache-Control"] = "no-cache"
    resp["X-Accel-Buffering"] = "no"  # disable nginx buffering for SSE
    return resp
