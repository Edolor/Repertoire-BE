from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    ContactViewSet,
    ConversationViewSet,
    DocumentSourcesView,
    DocumentViewSet,
    ExperienceViewSet,
    HeatmapPagesView,
    HealthView,
    HeatmapView,
    HonourViewSet,
    IngestRunViewSet,
    UsageView,
    WhoAmIView,
)

app_name = "command"

# No browsable root listing: every console route needs a signed-in owner.
router = DefaultRouter()
router.include_root_view = False
router.register("experiences", ExperienceViewSet)
router.register("honours", HonourViewSet)
router.register("contacts", ContactViewSet)
router.register("conversations", ConversationViewSet, basename="conversation")
router.register("documents", DocumentViewSet)
router.register("ingest-runs", IngestRunViewSet)

urlpatterns = [
    path("whoami/", WhoAmIView.as_view(), name="whoami"),
    path("usage/", UsageView.as_view(), name="usage"),
    path("health/", HealthView.as_view(), name="health"),
    path("heatmap/", HeatmapView.as_view(), name="heatmap"),
    path("heatmap/pages/", HeatmapPagesView.as_view(), name="heatmap-pages"),
    # Before the router, whose documents/<pk>/ would otherwise take "sources".
    path("documents/sources/", DocumentSourcesView.as_view(), name="document-sources"),
    *router.urls,
]
