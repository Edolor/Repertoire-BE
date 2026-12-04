from django.urls import path

from .views import message

app_name = "assistant"

urlpatterns = [
    path("message/", message, name="message"),
]
