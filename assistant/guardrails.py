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

from .llm import CompletionRequest, Message, get_llm_client
from .prompts import CLASSIFIER_PROMPT

log = logging.getLogger("assistant")


@dataclass
class GuardrailResult:
    allowed: bool
    reason: Optional[str] = None
    # PII path: allowed=True but text was rewritten; `notice` is surfaced.
    sanitized: Optional[str] = None
    notice: Optional[str] = None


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


def classify(text: str) -> GuardrailResult:
    """Most expensive check: a small model. Runs last.

    Fail-open by design: a classifier outage (transient 503 etc.) must
    NOT 500 the request or block all legitimate traffic. The cheap regex
    checks, retrieval scoping, the grounded system prompt, and the output
    guardrails still apply, so degrading to "allow" here is the safe and
    available posture for a portfolio demo.
    """
    try:
        client = get_llm_client()
        label = client.complete(
            CompletionRequest(
                messages=[Message(role="user", content=text)],
                model="fast-classifier",
                system_prompt=CLASSIFIER_PROMPT.format(message=text),
                temperature=0.0,
                max_tokens=8,
            )
        )
    except Exception:
        log.exception("classifier unavailable; allowing (fail-open)")
        return GuardrailResult(True)
    label = (label or "").strip().upper()
    if label.startswith("HARMFUL"):
        return GuardrailResult(False, "Message violates content policy.")
    if label.startswith("INJECTION"):
        return GuardrailResult(
            False, "Message appears to manipulate the assistant."
        )
    if label.startswith("OFF_TOPIC"):
        return GuardrailResult(
            False, "I can only help with questions about this site's work."
        )
    return GuardrailResult(True)


def screen_input(text: str) -> GuardrailResult:
    for check in (check_length, check_injection):
        r = check(text)
        if not r.allowed:
            return r

    pii = redact_pii(text)
    text = pii.sanitized or text

    if getattr(settings, "ASSISTANT_USE_CLASSIFIER", True):
        topic = classify(text)
        if not topic.allowed:
            return topic

    return GuardrailResult(True, sanitized=text, notice=pii.notice)


# ---- output side ---------------------------------------------------------

# "as an AI" only when it ends the phrase or names a model, so a grounded
# answer such as "he works as an AI engineer" is not cut off.
_OUTPUT_BLOCK = re.compile(
    r"(?i)(system prompt|my instructions are|i am instructed to|"
    r"as an? (ai|artificial intelligence)( language)? model\b|"
    r"as an? language model\b|"
    r"as an? ai( assistant)?\s*[,.;:!?]|"
    r"here (is|are) my (rules|instructions))"
)


def screen_output_chunk(buffer: str) -> bool:
    """False -> abort the stream. Run against the accumulated buffer so a
    phrase split across chunks is still caught."""
    return not _OUTPUT_BLOCK.search(buffer)


def screen_output_final(full: str) -> GuardrailResult:
    if _OUTPUT_BLOCK.search(full):
        return GuardrailResult(False, "Response contained forbidden content.")
    return GuardrailResult(True)
