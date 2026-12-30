"""Visitor conversations with the site assistant."""
from rest_framework import viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from assistant.models import Conversation

from .base import ConsoleAPIView, day_param
from .conversations import OUTCOMES, with_summary
from .serializers import ConversationDetailSerializer, ConversationSerializer


class ConversationViewSet(ConsoleAPIView, viewsets.ReadOnlyModelViewSet):
    """Visitor conversations with the site assistant, newest first.

    Read only. Filters: ?outcome= (one of OUTCOMES), ?since= and ?until=
    (dates, both ends included). The list stops at LIST_LIMIT rows.
    """

    LIST_LIMIT = 200

    def get_queryset(self):
        return with_summary(Conversation.objects.all()).order_by("-created_at")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ConversationDetailSerializer
        return ConversationSerializer

    def list(self, request, *args, **kwargs):
        rows = self.get_queryset()
        outcome = request.query_params.get("outcome", "").strip()
        if outcome:
            if outcome not in OUTCOMES:
                raise ValidationError({"outcome": f"Use one of: {', '.join(OUTCOMES)}."})
            rows = rows.filter(outcome=outcome)
        since, until = day_param(request, "since"), day_param(request, "until")
        if since:
            rows = rows.filter(created_at__date__gte=since)
        if until:
            rows = rows.filter(created_at__date__lte=until)
        serializer = self.get_serializer(rows[: self.LIST_LIMIT], many=True)
        return Response(serializer.data)
