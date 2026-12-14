"""Staff/superuser moderation admin configuration for contacts & reports."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from apps.contacts.models import (
    ContactInvitation,
    ContactRelationship,
    ContactRequest,
    UserBlock,
    UserReport,
)


@admin.register(UserReport)
class UserReportAdmin(admin.ModelAdmin):
    list_display = ("id", "category", "status", "created_at")
    list_filter = ("status", "category")
    readonly_fields = (
        "id",
        "reporter_auth_user_id",
        "reported_auth_user_id",
        "reported_group_id",
        "category",
        "description",
        "created_at",
        "updated_at",
    )
    fields = (
        "id",
        "category",
        "status",
        "description",
        "reported_group_id",
        "created_at",
        "updated_at",
    )

    def has_module_permission(self, request: HttpRequest) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_view_permission(self, request: HttpRequest, obj: UserReport | None = None) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_change_permission(self, request: HttpRequest, obj: UserReport | None = None) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: UserReport | None = None) -> bool:
        return False


admin.site.unregister(UserReport)
admin.site.register(UserReport, UserReportAdmin)

# Do not expose private social graphs or invite tokens casually in default admin
for _hidden_model in (ContactInvitation, ContactRequest, ContactRelationship, UserBlock):
    if _hidden_model in admin.site._registry:
        admin.site.unregister(_hidden_model)
