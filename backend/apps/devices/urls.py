from django.urls import path

from apps.devices.views import MeDevicesListView
from apps.e2ee.views import E2eeDeviceRevokeView

urlpatterns = [
    path("me/devices/", MeDevicesListView.as_view(), name="api-me-devices"),
    path(
        "me/devices/<uuid:device_id>/revoke/",
        E2eeDeviceRevokeView.as_view(),
        name="api-me-device-revoke",
    ),
]
