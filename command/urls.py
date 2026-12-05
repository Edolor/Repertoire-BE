from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import ContactViewSet, ExperienceViewSet, HonourViewSet, WhoAmIView

app_name = "command"

# No browsable root listing: every console route needs a signed-in owner.
router = DefaultRouter()
router.include_root_view = False
router.register("experiences", ExperienceViewSet)
router.register("honours", HonourViewSet)
router.register("contacts", ContactViewSet)

urlpatterns = [
    path("whoami/", WhoAmIView.as_view(), name="whoami"),
    *router.urls,
]
