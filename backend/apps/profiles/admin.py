from django.contrib import admin
from django.http import HttpRequest

from apps.profiles.models import UserProfile


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("display_name", "account_status", "created_at", "updated_at")
    list_filter = ("account_status",)
    readonly_fields = ("id", "auth_user_id", "created_at", "updated_at")
    search_fields = ("display_name",)

    def has_delete_permission(self, request: HttpRequest, obj: UserProfile | None = None) -> bool:
        return bool(request.user and request.user.is_superuser)
