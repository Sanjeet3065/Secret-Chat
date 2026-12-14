from django.urls import path

from apps.profiles.views import MeProfileView, MeStatusView

urlpatterns = [
    path("me/", MeProfileView.as_view(), name="api-me-profile"),
    path("me/status/", MeStatusView.as_view(), name="api-me-status"),
]
