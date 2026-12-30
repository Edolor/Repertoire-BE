from django.urls import path
from rest_framework.routers import DefaultRouter

from .about_api import ExperienceViewSet, HonourViewSet
from .activity_api import AuditRestoreView, AuditView
from .base import WhoAmIView
from .contact_api import ContactViewSet
from .conversations_api import ConversationViewSet, MessageViewSet
from .documents_api import DocumentSourcesView, DocumentViewSet, IngestRunViewSet
from .insights_api import HealthView, HeatmapPagesView, HeatmapView, SummaryView, UsageView

app_name = "command"

# No browsable root listing: every console route needs a signed-in owner.
router = DefaultRouter()
router.include_root_view = False
router.register("experiences", ExperienceViewSet)
router.register("honours", HonourViewSet)
router.register("contacts", ContactViewSet)
router.register("conversations", ConversationViewSet, basename="conversation")
router.register("messages", MessageViewSet, basename="message")
router.register("documents", DocumentViewSet)
router.register("ingest-runs", IngestRunViewSet)

urlpatterns = [
    path("whoami/", WhoAmIView.as_view(), name="whoami"),
    path("summary/", SummaryView.as_view(), name="summary"),
    path("audit/", AuditView.as_view(), name="audit"),
    path("audit/<uuid:pk>/restore/", AuditRestoreView.as_view(), name="audit-restore"),
    path("usage/", UsageView.as_view(), name="usage"),
    path("health/", HealthView.as_view(), name="health"),
    path("heatmap/", HeatmapView.as_view(), name="heatmap"),
    path("heatmap/pages/", HeatmapPagesView.as_view(), name="heatmap-pages"),
    # Before the router, whose documents/<pk>/ would otherwise take "sources".
    path("documents/sources/", DocumentSourcesView.as_view(), name="document-sources"),
    *router.urls,
]
