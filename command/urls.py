from django.urls import path

from .views import WhoAmIView

app_name = "command"

urlpatterns = [
    path("whoami/", WhoAmIView.as_view(), name="whoami"),
]
