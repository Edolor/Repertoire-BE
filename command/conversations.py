"""Summary columns for the console's conversation list, worked out in SQL.

A conversation's outcome is the state of its latest message:

- answered: the model replied and nothing was blocked
- refused: a guardrail stopped it, on the question (input) or the reply (output)
- error: the model call failed
- empty: the model sent nothing back
- unfinished: the visitor asked and left before any reply was stored
"""
from django.db.models import (
    Case,
    CharField,
    Count,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Substr

from assistant.models import Message

OUTCOMES = ("answered", "refused", "error", "empty", "unfinished")

# Reasons the stream code stores that are failures, not guardrail refusals.
NOT_REFUSALS = ("", "error", "empty")


def _latest(field):
    return Subquery(
        Message.objects.filter(conversation=OuterRef("pk"))
        .order_by("-created_at", "-id")
        .values(field)[:1]
    )


def with_summary(conversations):
    first_question = Subquery(
        Message.objects.filter(conversation=OuterRef("pk"), role="user")
        .order_by("created_at", "id")
        .annotate(head=Substr("content", 1, 200))
        .values("head")[:1]
    )
    return conversations.annotate(
        first_question=first_question,
        last_role=_latest("role"),
        last_reason=_latest("blocked_reason"),
        message_count=Count("messages", distinct=True),
        refusals=Count(
            "messages",
            filter=~Q(messages__blocked_reason__in=NOT_REFUSALS),
            distinct=True,
        ),
        input_tokens=Sum("messages__input_tokens", output_field=IntegerField()),
        output_tokens=Sum("messages__output_tokens", output_field=IntegerField()),
    ).annotate(
        outcome=Case(
            When(last_role__isnull=True, then=Value("unfinished")),
            When(last_reason="error", then=Value("error")),
            When(last_reason="empty", then=Value("empty")),
            When(last_role="model", last_reason="", then=Value("answered")),
            When(last_role="user", last_reason="", then=Value("unfinished")),
            default=Value("refused"),
            output_field=CharField(),
        ),
        refusal_stage=Case(
            When(outcome="refused", last_role="user", then=Value("input")),
            When(outcome="refused", last_role="model", then=Value("output")),
            default=Value(""),
            output_field=CharField(),
        ),
    )
