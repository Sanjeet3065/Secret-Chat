"""WebSocket URL routing for Django Channels ASGI server."""

from django.urls import re_path

from apps.common.ws_auth import AuthWebsocketConsumer

websocket_urlpatterns = [
    re_path(r"^ws/v1/connect/?$", AuthWebsocketConsumer.as_asgi()),
]
