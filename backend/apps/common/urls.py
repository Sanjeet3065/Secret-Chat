"""Common infrastructure endpoints under /api/v1/."""

from django.urls import path

from apps.common.views import HealthCheckView
from apps.common.ws_auth import WebSocketTicketView

urlpatterns = [
    path("health/", HealthCheckView.as_view(), name="api-health"),
    path("ws/ticket/", WebSocketTicketView.as_view(), name="api-ws-ticket"),
]
