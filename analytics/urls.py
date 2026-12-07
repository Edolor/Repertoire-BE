from django.urls import path

from .views import clicks

app_name = "analytics"

urlpatterns = [
    path("clicks/", clicks, name="clicks"),
]
