"""
Hybrid retrieval: pgvector nearest neighbours and Postgres full-text
search, fused with reciprocal rank fusion. Only `is_embedded=True` rows
with a non-null embedding are eligible, so the Django-admin curation
switch directly controls what the assistant can ground on.

Vector search finds passages that mean the same thing in other words;
full-text search finds the exact names a visitor types (Reelkit, PST
2025, Canvas Grader) that an embedding can blur. Each ranks its own top
CANDIDATES, and a passage's fused score is the sum of 1 / (RRF_K + rank)
over the lists it appears in.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from pgvector.django import CosineDistance

from . import ratelimit, tracing
from .llm import CompletionRequest, Message, get_llm_client
from .llm.modelmap import resolve as resolve_model
from .models import Document
from .prompts import REWRITE_PROMPT

log = logging.getLogger("assistant")

# Longest search text used when a follow-up could not be rewritten.
FALLBACK_QUERY_CHARS = 2000


@dataclass
class Retrieved:
    source_url: str
    title: str
    chunk: str
    distance: float
    score: float = 0.0


CANDIDATES = 20
RRF_K = 60
# Mena's name is in nearly every question and says nothing about which
# passage answers it. Full-text search leaves it out, and so does the
# question's embedding: most pages speak in the first person, so a name
# in the question pulls it toward the few third-person sources (cards,
# notes, the résumé) whatever was asked.
NAME_TERMS = {"mena", "aghoghomena", "akasukpe", "mena's"}
_NAME = re.compile(r"\b(?:aghoghomena|mena|akasukpe)(?:'s)?\b\s*", re.I)


def without_name(question: str) -> str:
    """The question with Mena's name taken out, unless that leaves next
    to nothing ("Who is Mena?")."""
    stripped = re.sub(r"\s+", " ", _NAME.sub("", question)).strip()
    return stripped if len(re.findall(r"\w+", stripped)) >= 3 else question


TITLE_SUFFIX = re.compile(r"\s*\|\s*Aghoghomena Akasukpe\s*$")


def clean_title(title: str) -> str:
    """"Work | Aghoghomena Akasukpe" becomes "Work". Every page carries
    the name, so it tells the model and the reader nothing."""
    return TITLE_SUFFIX.sub("", re.sub(r"\s+", " ", title or "")).strip()


def rrf(rankings: list[list[int]], k: int = RRF_K) -> list[tuple[int, float]]:
    """Reciprocal rank fusion of ranked id lists, best first. Ties keep
    the order in which ids were first seen."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    order = {doc_id: i for i, doc_id in enumerate(scores)}
    return sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))


def cap_per_source(items: list, k: int, per_source: int) -> list:
    """The first k items, with at most per_source from any one URL, so
    one long page cannot fill the whole context."""
    out, counts = [], {}
    for item in items:
        n = counts.get(item.source_url, 0)
        if n >= per_source:
            continue
        counts[item.source_url] = n + 1
        out.append(item)
        if len(out) == k:
            break
    return out


def _lexical_query(text: str) -> SearchQuery | None:
    words = []
    for w in re.findall(r"\w[\w'.+#-]*\w|\w", text.lower()):
        if len(w) > 1 and w not in NAME_TERMS and w not in words:
            words.append(w)
    query = None
    for w in words[:30]:
        q = SearchQuery(w, config="english", search_type="plain")
        query = q if query is None else query | q
    return query


def standalone_question(question: str, previous: str) -> str:
    """A follow-up such as "tell me about the last one", written out in
    full so it can be searched. If the model fails, the question is
    searched together with the exchanges before it."""
    req = CompletionRequest(
        messages=[Message(role="user", content=question)],
        model="fast-classifier",
        system_prompt=REWRITE_PROMPT.format(previous=previous),
        temperature=0.0,
        max_tokens=80,
    )
    with tracing.span("rewrite_follow_up", tracing.LLM) as span:
        tracing.llm_request(
            span,
            model=resolve_model(req.model),
            system=req.system_prompt,
            messages=req.messages,
            params={"temperature": req.temperature, "max_tokens": req.max_tokens},
        )
        parts, in_tok, out_tok = [], None, None
        try:
            for chunk in get_llm_client().stream(req):
                parts.append(chunk.text)
                in_tok = chunk.input_tokens or in_tok
                out_tok = chunk.output_tokens or out_tok
        except Exception as exc:
            log.exception("follow-up rewrite failed; searching with the history")
            tracing.error(span, exc, "rewrite failed")
            parts = []
        rewritten = "".join(parts).strip()
        ratelimit.add_spend((in_tok or 0) + (out_tok or 0))
        tracing.llm_response(
            span, text=rewritten, input_tokens=in_tok, output_tokens=out_tok
        )
    if rewritten:
        return rewritten
    # The speaker names would match pages about assistants.
    history = re.sub(r"^(Visitor|Assistant): ", "", previous, flags=re.M)
    return f"{question}\n{history}"[:FALLBACK_QUERY_CHARS]


def retrieve(query: str, k: int | None = None) -> list[Retrieved]:
    with tracing.span("retrieve", tracing.RETRIEVER) as span:
        tracing.set_input(span, tracing.private_text(query))
        items = _retrieve(query, k or settings.ASSISTANT_RETRIEVAL_K)
        tracing.documents(span, items)
        return items


def _retrieve(query: str, k: int) -> list[Retrieved]:
    text = without_name(query)
    with tracing.span("embed_query", tracing.EMBEDDING) as span:
        tracing.embedding(span, model=resolve_model("default-embed"), text=text)
        vector = (
            get_llm_client()
            .embed(text, model="default-embed", task_type="RETRIEVAL_QUERY")
            .vector
        )
        tracing.set_attrs(span, {"assistant.embedding.dimensions": len(vector)})
    if not vector:
        return []

    eligible = Document.objects.filter(
        is_embedded=True, embedding__isnull=False
    ).defer("embedding")
    by_vector = list(
        eligible.annotate(distance=CosineDistance("embedding", vector))
        .order_by("distance")[:CANDIDATES]
    )
    ranked = [[d.pk for d in by_vector]]
    lexical = _lexical_query(query)
    if lexical is not None:
        # Ranked on the fly: a few hundred chunks need no index.
        doc = SearchVector("title", weight="A", config="english") + SearchVector(
            "chunk", weight="B", config="english"
        )
        ranked.append(
            list(
                eligible.annotate(rank=SearchRank(doc, lexical, normalization=1))
                .filter(rank__gt=0)
                .order_by("-rank", "pk")
                .values_list("pk", flat=True)[:CANDIDATES]
            )
        )

    fused = rrf(ranked)
    docs = {d.pk: d for d in by_vector}
    missing = [pk for pk, _ in fused if pk not in docs]
    docs.update({d.pk: d for d in eligible.filter(pk__in=missing)})
    distance = {d.pk: float(d.distance) for d in by_vector}
    items = [
        Retrieved(
            source_url=docs[pk].source_url,
            title=docs[pk].title,
            chunk=docs[pk].chunk,
            distance=distance.get(pk, 1.0),
            score=score,
        )
        for pk, score in fused
    ]
    return cap_per_source(items, k, settings.ASSISTANT_RETRIEVAL_PER_SOURCE)


def build_context(items: list[Retrieved]) -> str:
    if not items:
        return ""
    # No leading [n] markers: the model echoes whatever delimiters it
    # sees, and we do not want bracket citations in the answer.
    blocks = []
    for r in items:
        head = clean_title(r.title) or r.source_url
        blocks.append(
            f"--- excerpt from {head} ({r.source_url}) ---\n{r.chunk}".strip()
        )
    return "\n\n".join(blocks)
