from django.contrib import admin
from django.http import HttpRequest

from apps.privacy.models import PrivacySettings


@admin.register(PrivacySettings)
class PrivacySettingsAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "group_add_permission",
        "last_seen_visibility",
        "read_receipts_enabled",
        "contact_discovery_enabled",
        "updated_at",
    )
    readonly_fields = ("id", "auth_user_id", "created_at", "updated_at")

    def has_delete_permission(
        self, request: HttpRequest, obj: PrivacySettings | None = None
    ) -> bool:
        return bool(request.user and request.user.is_superuser)
