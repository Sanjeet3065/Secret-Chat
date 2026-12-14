from django.contrib import admin
from django.http import HttpRequest

from apps.devices.models import UserDevice


@admin.register(UserDevice)
class UserDeviceAdmin(admin.ModelAdmin):
    list_display = ("id", "device_label", "platform", "last_active_at", "revoked_at")
    list_filter = ("platform",)
    readonly_fields = ("id", "auth_user_id", "created_at", "last_active_at", "revoked_at")

    def has_delete_permission(self, request: HttpRequest, obj: UserDevice | None = None) -> bool:
        return bool(request.user and request.user.is_superuser)
