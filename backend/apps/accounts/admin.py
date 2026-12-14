"""Strictly restricted Django Admin configuration for identity mapping and audit logs."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from apps.accounts.models import AuditEvent, PrivateIdentityMapping


@admin.register(PrivateIdentityMapping)
class PrivateIdentityMappingAdmin(admin.ModelAdmin):
    """Strictly hides private identity mappings and HMAC secrets from ordinary staff."""

    list_display = ("masked_mapping_id", "created_at", "updated_at")
    exclude = ("phone_hmac", "auth_user_id")
    readonly_fields = ("masked_mapping_id", "created_at", "updated_at")
    search_fields = ()

    @admin.display(description="Mapping Reference")
    def masked_mapping_id(self, obj: PrivateIdentityMapping) -> str:
        return f"map:{str(obj.id)[:8]}"

    def has_module_permission(self, request: HttpRequest) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_view_permission(
        self, request: HttpRequest, obj: PrivateIdentityMapping | None = None
    ) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: PrivateIdentityMapping | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: PrivateIdentityMapping | None = None
    ) -> bool:
        return False


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only non-PII security audit stream restricted to superusers."""

    list_display = ("event_type", "event_reference", "created_at")
    list_filter = ("event_type",)
    readonly_fields = ("id", "actor_auth_user_id", "event_type", "event_reference", "created_at")
    ordering = ("-created_at",)

    def has_module_permission(self, request: HttpRequest) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: AuditEvent | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: AuditEvent | None = None) -> bool:
        return False
