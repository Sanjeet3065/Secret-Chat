from django.urls import path

from apps.sessions.views import MeSessionsListView

urlpatterns = [
    path("me/sessions/", MeSessionsListView.as_view(), name="api-me-sessions"),
]
