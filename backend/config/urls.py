"""Root HTTP URL routing for Privacy Messaging Platform backend."""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "api/v1/",
        include(
            [
                path("", include("apps.common.urls")),
                path("", include("apps.profiles.urls")),
                path("", include("apps.privacy.urls")),
                path("", include("apps.devices.urls")),
                path("", include("apps.sessions.urls")),
                path("", include("apps.messaging.urls")),
                path("", include("apps.contacts.urls")),
                path("", include("apps.groups.urls")),
                path("", include("apps.media.urls")),
                path("", include("apps.calls.urls")),
                path("", include("apps.e2ee.urls")),
            ]
        ),
    ),
]
