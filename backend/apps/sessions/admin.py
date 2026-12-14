from django.contrib import admin
from django.http import HttpRequest

from apps.sessions.models import UserSession


@admin.register(UserSession)
class UserSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "last_active_at", "revoked_at")
    readonly_fields = ("id", "auth_user_id", "created_at", "last_active_at", "revoked_at")
    exclude = ("session_reference",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: UserSession | None = None) -> bool:
        return bool(request.user and request.user.is_superuser)
