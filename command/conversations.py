"""Summary columns for the console's conversation list, worked out in SQL.

A conversation's outcome is the state of its latest message:

- answered: the model replied and nothing was blocked
- refused: a guardrail stopped it, on the question (input) or the reply (output)
- error: the model call failed
- empty: the model sent nothing back
- unfinished: the visitor asked and left before any reply was stored

Its review is where the owner's verdicts on the answers stand: bad if any
answer is bad, else unreviewed while an answered reply has no verdict, else
good, and "" when there was nothing to judge.
"""
import uuid
from datetime import datetime, timezone

from django.db.models import (
    Case,
    CharField,
    Count,
    Exists,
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

# Message.block_detail in plain words.
BLOCK_LABELS = {
    # On the question.
    "length": "The question was too long",
    "injection": "The question looked like an attempt to change the instructions",
    "classifier": "The topic check refused the question",
    # On the answer.
    "blocked_phrase": "The answer talked about its own instructions or being a model",
    "instruction_leak": "The answer repeated the assistant's instructions",
    "link": "The answer linked to a site that is not in its sources",
}


def _latest(field):
    return Subquery(
        Message.objects.filter(conversation=OuterRef("pk"))
        .order_by("-created_at", "-id")
        .values(field)[:1]
    )


def _any_answer(**conditions):
    return Exists(
        Message.objects.filter(conversation=OuterRef("pk"), role="model", **conditions)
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
        review=Case(
            When(_any_answer(verdict=Message.BAD), then=Value("bad")),
            When(_any_answer(verdict="", blocked_reason=""), then=Value("unreviewed")),
            When(_any_answer(verdict=Message.GOOD), then=Value("good")),
            default=Value(""),
            output_field=CharField(),
        ),
    )


def mentioning(conversations, text):
    """Conversations where some message contains the text, case ignored."""
    return conversations.filter(
        Exists(Message.objects.filter(conversation=OuterRef("pk"), content__icontains=text))
    )


# A place in the list: the time and id of the last row shown. The id settles
# the order of rows that share a time, so none is skipped or shown twice.
_CURSOR_TIME = "%Y-%m-%dT%H:%M:%S.%fZ"


def cursor_after(conversation):
    at = conversation.created_at.astimezone(timezone.utc)
    return f"{at.strftime(_CURSOR_TIME)}_{conversation.pk}"


def older_than(conversations, cursor):
    """The rows after that place. ValueError if it is not a cursor."""
    at, _, pk = cursor.partition("_")
    at = datetime.strptime(at, _CURSOR_TIME).replace(tzinfo=timezone.utc)
    return conversations.filter(
        Q(created_at__lt=at) | Q(created_at=at, pk__lt=uuid.UUID(pk))
    )


def with_question(answers):
    """Each answer with the question it replied to: the last one before it
    that no guard refused."""
    question = (
        Message.objects.filter(
            conversation=OuterRef("conversation"), role="user", blocked_reason=""
        )
        .filter(
            Q(created_at__lt=OuterRef("created_at"))
            | Q(created_at=OuterRef("created_at"), id__lt=OuterRef("id"))
        )
        .order_by("-created_at", "-id")
    )
    return answers.annotate(
        question=Subquery(question.values("content")[:1]),
        asked_at=Subquery(question.values("created_at")[:1]),
    )


def reviewed_answers():
    """Answers with a verdict, newest first, each with its question."""
    answers = Message.objects.filter(role="model").exclude(verdict="")
    return with_question(answers).order_by("-created_at", "-id")
