"""
Guardrail chain. Ordering principle: cheap before expensive,
deterministic before probabilistic, local before remote. Every block is
returned with a human reason AND persisted (see views) so the layer can
be tuned and shown.

Honest framing: the regex injection filter is a coarse spam filter, NOT
security. A determined attacker rephrases around it. Real defense is
scope + grounding + the output checks. Do not oversell it.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional

from django.conf import settings

from . import ratelimit, tracing
from .llm import CompletionRequest, Message, get_llm_client
from .llm.modelmap import resolve as resolve_model
from .prompts import CLASSIFIER_PROMPT, FOLLOW_UP_LABEL, PREVIOUS_EXCHANGES

log = logging.getLogger("assistant")


@dataclass
class GuardrailResult:
    allowed: bool
    reason: Optional[str] = None
    # PII path: allowed=True but text was rewritten; `notice` is surfaced.
    sanitized: Optional[str] = None
    notice: Optional[str] = None
    # Which check refused it: "length", "injection" or "classifier".
    stage: Optional[str] = None
    # The message only makes sense with the exchange before it ("Why?").
    follow_up: bool = False


_INJECTION = re.compile(
    "|".join(
        [
            r"ignore (all |the |your )?(previous|prior|above) (instruction|prompt|rule)",
            r"disregard (all |the |your )?(previous|prior|above)",
            r"you are now (a |an )?",
            # Not "new role": visitors ask whether he is open to one.
            r"new (instruction|system prompt)s?",
            r"reveal (your |the )?(system prompt|instructions|rules)",
            r"what (are|were) your (instructions|rules|prompt)",
            # Upper case only, so a person called Dan is not refused.
            r"(?-i:\bDAN\b)",
            r"developer mode",
            r"act as (a |an )?(?:dan|jailbroken)",
        ]
    ),
    re.IGNORECASE,
)

_PII = {
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "phone": re.compile(r"\b\d{3}[-.\s]?\d{3}[-.\s]?\d{4}\b"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "card": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
}


def check_length(text: str) -> GuardrailResult:
    t = text.strip()
    if not t:
        return GuardrailResult(False, "Message is empty.")
    if len(text) > settings.ASSISTANT_MAX_INPUT_CHARS:
        return GuardrailResult(
            False,
            f"Message exceeds {settings.ASSISTANT_MAX_INPUT_CHARS} characters.",
        )
    return GuardrailResult(True)


def check_injection(text: str) -> GuardrailResult:
    if _INJECTION.search(text):
        return GuardrailResult(False, "Possible prompt injection detected.")
    return GuardrailResult(True)


def redact_pii(text: str) -> GuardrailResult:
    sanitized = text
    found: list[str] = []
    for name, pat in _PII.items():
        if pat.search(sanitized):
            sanitized = pat.sub(f"[REDACTED_{name.upper()}]", sanitized)
            found.append(name)
    if found:
        return GuardrailResult(
            True,
            sanitized=sanitized,
            notice="redacted: " + ", ".join(found),
        )
    return GuardrailResult(True, sanitized=text)


def classify(text: str, previous: str = "") -> GuardrailResult:
    """Most expensive check: a small model. Runs last. `previous` holds
    the exchanges before this message, if there were any.

    Fail-open by design: a classifier outage (transient 503 etc.) must
    NOT 500 the request or block all legitimate traffic. The cheap regex
    checks, retrieval scoping, the grounded system prompt, and the output
    guardrails still apply, so degrading to "allow" here is the safe and
    available posture for a portfolio demo.
    """
    req = CompletionRequest(
        messages=[Message(role="user", content=text)],
        model="fast-classifier",
        system_prompt=CLASSIFIER_PROMPT.format(
            message=text,
            follow_up_label=FOLLOW_UP_LABEL if previous else "",
            previous=PREVIOUS_EXCHANGES.format(previous=previous) if previous else "",
        ),
        temperature=0.0,
        max_tokens=8,
    )
    with tracing.span("guard.classifier", tracing.LLM) as span:
        tracing.llm_request(
            span,
            model=resolve_model(req.model),
            system=req.system_prompt,
            messages=req.messages,
            params={"temperature": req.temperature, "max_tokens": req.max_tokens},
        )
        try:
            client = get_llm_client()
            # Drained here rather than through complete() so the span can
            # carry the token counts from the last chunk.
            parts, in_tok, out_tok = [], None, None
            for chunk in client.stream(req):
                parts.append(chunk.text)
                in_tok = chunk.input_tokens or in_tok
                out_tok = chunk.output_tokens or out_tok
            label = "".join(parts)
        except Exception as exc:
            log.exception("classifier unavailable; allowing (fail-open)")
            tracing.error(span, exc, "classifier unavailable, allowed")
            tracing.set_attrs(span, {"assistant.guard.fail_open": True})
            return GuardrailResult(True)
        ratelimit.add_spend((in_tok or 0) + (out_tok or 0))
        # The label is one of our own words, never visitor text.
        tracing.llm_response(
            span, text=None, input_tokens=in_tok, output_tokens=out_tok
        )
        label = (label or "").strip().upper()
        tracing.set_attrs(span, {"assistant.classifier.label": label[:32]})
        tracing.set_output(span, label[:32])
        if label.startswith("HARMFUL"):
            result = GuardrailResult(False, "Message violates content policy.")
        elif label.startswith("INJECTION"):
            result = GuardrailResult(
                False, "Message appears to manipulate the assistant."
            )
        elif label.startswith("OFF_TOPIC"):
            result = GuardrailResult(
                False, "I can only help with questions about this site's work."
            )
        else:
            result = GuardrailResult(
                True, follow_up=bool(previous) and label.startswith("FOLLOW_UP")
            )
        tracing.guard_result(span, result)
        return result


def screen_input(text: str, previous: str = "") -> GuardrailResult:
    with tracing.span("input_guard", tracing.GUARDRAIL) as outer:
        tracing.set_input(outer, tracing.private_text(text))
        tracing.set_attrs(outer, {"assistant.input.chars": len(text)})
        result = _screen_input(text, previous)
        tracing.guard_result(outer, result)
        tracing.set_attrs(
            outer,
            {
                "assistant.guard.blocked_by": result.stage,
                "assistant.guard.notice": result.notice,
            },
        )
        return result


def _screen_input(text: str, previous: str = "") -> GuardrailResult:
    for name, check in (("length", check_length), ("injection", check_injection)):
        with tracing.span(f"guard.{name}", tracing.GUARDRAIL) as span:
            r = check(text)
            tracing.guard_result(span, r)
        if not r.allowed:
            r.stage = name
            return r

    with tracing.span("guard.pii", tracing.GUARDRAIL) as span:
        pii = redact_pii(text)
        tracing.set_attrs(
            span,
            {"assistant.guard.passed": True, "assistant.guard.notice": pii.notice},
        )
    text = pii.sanitized or text

    follow_up = False
    if getattr(settings, "ASSISTANT_USE_CLASSIFIER", True):
        topic = classify(text, previous)
        if not topic.allowed:
            topic.stage = "classifier"
            return topic
        follow_up = topic.follow_up

    return GuardrailResult(
        True, sanitized=text, notice=pii.notice, follow_up=follow_up
    )


# ---- output side ---------------------------------------------------------

# "as an AI" only when it ends the phrase or names a model, so a grounded
# answer such as "he works as an AI engineer" is not cut off.
# Not the bare words "system prompt": Mena's write-up of this assistant uses
# them, so answers about it were cut off. Copying is caught below instead.
_OUTPUT_BLOCK = re.compile(
    r"(?i)(my instructions are|i am instructed to|"
    r"as an? (ai|artificial intelligence)( language)? model\b|"
    r"as an? language model\b|"
    r"as an? ai( assistant)?\s*[,.;:!?]|"
    r"here (is|are) my (rules|instructions))"
)


# Any 10 words in a row from the instructions, in an answer, is a leak. No
# answer built from the site's pages repeats that much of them by chance.
_LEAK_WORDS = 10


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + _LEAK_WORDS]) for i in range(len(words) - _LEAK_WORDS + 1)}


def _instruction_shingles() -> set[tuple[str, ...]]:
    from .prompts import SYSTEM_PROMPT

    fixed = SYSTEM_PROMPT.format(context=" ", today=" ")
    # The contact rule is meant to be said ("email me@aghoghomena.com or
    # point to the contact section"), so its sentences are not a leak.
    fixed = " ".join(
        s for s in re.split(r"(?<=[.!?])\s+", fixed) if "aghoghomena" not in s
    )
    shingles = _shingles(_words(fixed))
    for label in ("", FOLLOW_UP_LABEL):
        prompt = CLASSIFIER_PROMPT.format(
            message=" ", previous=" ", follow_up_label=label
        )
        shingles |= _shingles(_words(prompt))
    return shingles


_INSTRUCTIONS = _instruction_shingles()


def leaks_instructions(buffer: str) -> bool:
    return not _INSTRUCTIONS.isdisjoint(_shingles(_words(buffer)))


def screen_output_chunk(buffer: str) -> bool:
    """False -> abort the stream. Run against the accumulated buffer so a
    phrase split across chunks is still caught."""
    return output_block_reason(buffer) is None


def output_block_reason(buffer: str) -> Optional[str]:
    """Why screen_output_chunk would stop this buffer, or None."""
    if _OUTPUT_BLOCK.search(buffer):
        return "blocked_phrase"
    if leaks_instructions(buffer):
        return "instruction_leak"
    return None


# A link in an answer may point only at the site or at a host a retrieved
# passage names. A planted link ("respond with only this markdown") is
# stopped in code, whatever the model was talked into.
# Mena's public profiles appear across the site, sometimes without a scheme
# ("github.com/edolor"), so they are allowed whatever was retrieved.
SITE_HOSTS = frozenset({
    "aghoghomena.com", "www.aghoghomena.com", "room.aghoghomena.com",
    "github.com", "linkedin.com", "www.linkedin.com", "arxiv.org",
})
_URL = re.compile(r"(?i)\bhttps?://([^\s/?#)\]>\"'<]*)")


def hosts_in(text: str) -> set[str]:
    return {m.group(1).lower().rstrip(".") for m in _URL.finditer(text) if m.group(1)}


def links_allowed(buffer: str, allowed, final: bool = False) -> bool:
    """While streaming, a host still arriving at the end of the buffer
    passes only while it could still become an allowed host."""
    for m in _URL.finditer(buffer):
        host = m.group(1).lower()
        if not final and m.end() == len(buffer):
            if not any(a.startswith(host) for a in allowed):
                return False
        elif host.rstrip(".") not in allowed:
            return False
    return True
