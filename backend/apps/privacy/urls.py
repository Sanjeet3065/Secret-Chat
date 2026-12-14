from django.urls import path

from apps.privacy.views import MePrivacyView

urlpatterns = [
    path("me/privacy/", MePrivacyView.as_view(), name="api-me-privacy"),
]
