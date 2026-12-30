"""Visitor conversations with the site assistant, and the owner's review of
its answers."""
import json
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.http import HttpResponse
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.fields import DateTimeField
from rest_framework.response import Response

from assistant.models import Conversation, Message

from .base import AuditedWritesMixin, ConsoleAPIView, day_param
from .conversations import (
    cursor_after,
    mentioning,
    older_than,
    reviewed_answers,
    with_summary,
)
from .models import AuditEntry
from .serializers import (
    ConversationDetailSerializer,
    ConversationFilterSerializer,
    ConversationSerializer,
    ReviewExportFilterSerializer,
    ReviewSerializer,
)


class ConversationViewSet(ConsoleAPIView, viewsets.ReadOnlyModelViewSet):
    """Visitor conversations with the site assistant, newest first.

    Read only. Filters: ?q= (words in any message), ?outcome= (one of
    OUTCOMES), ?review=, ?since= and ?until= (days in ?tz=, both ends
    included). With ?paged=1 the answer is {"results", "next"}, and ?before=
    takes that next. Without it, a plain list that stops at LIST_LIMIT rows.
    """

    LIST_LIMIT = 200
    PAGE_SIZE = 50

    def get_queryset(self):
        return with_summary(Conversation.objects.all()).order_by("-created_at", "-id")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ConversationDetailSerializer
        return ConversationSerializer

    def _filtered(self, request):
        filters = ConversationFilterSerializer(data=request.query_params.dict())
        filters.is_valid(raise_exception=True)
        asked = filters.validated_data
        rows = self.get_queryset()
        if asked["q"]:
            rows = mentioning(rows, asked["q"])
        for name in ("outcome", "review"):
            if asked[name]:
                rows = rows.filter(**{name: asked[name]})
        since, until = day_param(request, "since"), day_param(request, "until")
        if since:
            rows = rows.filter(
                created_at__gte=datetime.combine(since, time.min, asked["tz"])
            )
        # There is no day after the last one Python knows.
        if until and until < date.max:
            rows = rows.filter(
                created_at__lt=datetime.combine(until + timedelta(days=1), time.min, asked["tz"])
            )
        before = request.query_params.get("before", "")
        if before:
            try:
                rows = older_than(rows, before)
            except ValueError:
                raise ValidationError({"before": "Use the next value of the page before."})
        return rows

    def list(self, request, *args, **kwargs):
        rows = self._filtered(request)
        if request.query_params.get("paged") != "1":
            serializer = self.get_serializer(rows[: self.LIST_LIMIT], many=True)
            return Response(serializer.data)
        # One more than fits says whether there is another page.
        rows = list(rows[: self.PAGE_SIZE + 1])
        page = rows[: self.PAGE_SIZE]
        return Response({
            "results": self.get_serializer(page, many=True).data,
            "next": cursor_after(page[-1]) if len(rows) > len(page) else None,
        })


def _review_log(message):
    # The note can quote the visitor, and the log outlives the conversation,
    # so only the note's length goes in.
    return {
        "id": message.pk,
        "verdict": message.verdict,
        "note_length": len(message.review_note),
    }


class MessageViewSet(
    ConsoleAPIView, AuditedWritesMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet
):
    """PATCH {"verdict", "review_note"} on one of the assistant's answers.
    GET export/ downloads the reviewed ones, one JSON object a line."""

    queryset = Message.objects.filter(role="model")
    serializer_class = ReviewSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def perform_update(self, serializer):
        with transaction.atomic():
            message = self._lock(serializer.instance)
            old_note, before = message.review_note, _review_log(message)
            serializer.instance = message
            serializer.save()
            after = _review_log(message)
            if after != before or message.review_note != old_note:
                AuditEntry.objects.create(
                    actor_email=self.request.user.email,
                    action=AuditEntry.UPDATE,
                    model=message._meta.label_lower,
                    object_id=str(message.pk),
                    before=before,
                    after=after,
                )

    @action(detail=False)
    def export(self, request):
        filters = ReviewExportFilterSerializer(data=request.query_params.dict())
        filters.is_valid(raise_exception=True)
        verdict = filters.validated_data["verdict"]
        answers = reviewed_answers()
        if verdict:
            answers = answers.filter(verdict=verdict)
        as_text = DateTimeField().to_representation
        lines = [
            json.dumps({
                "question": answer.question or "",
                "answer": answer.content,
                "verdict": answer.verdict,
                "note": answer.review_note,
                "sources": answer.sources,
                "asked_at": answer.asked_at and as_text(answer.asked_at),
            }) + "\n"
            for answer in answers
        ]
        name = f"{verdict or 'reviewed'}-answers.ndjson"
        return HttpResponse(
            "".join(lines),
            content_type="application/x-ndjson",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )
