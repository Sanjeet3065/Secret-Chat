"""Metadata-only superuser admin for group conversations (no message content/member PII)."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from apps.groups.models import GroupConversation, GroupMembershipAuditEvent


@admin.register(GroupConversation)
class GroupConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "last_seq", "is_deleted", "created_at")
    readonly_fields = ("id", "last_seq", "current_key_epoch", "created_at", "updated_at")
    fields = ("id", "last_seq", "current_key_epoch", "is_deleted", "created_at", "updated_at")

    def has_module_permission(self, request: HttpRequest) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_view_permission(
        self, request: HttpRequest, obj: GroupConversation | None = None
    ) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: GroupConversation | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: GroupConversation | None = None
    ) -> bool:
        return False


if GroupMembershipAuditEvent in admin.site._registry:
    admin.site.unregister(GroupMembershipAuditEvent)
