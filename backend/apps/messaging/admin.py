"""Restricted metadata-only Django admin view for Phase 05 messaging models."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from apps.messaging.models import DirectConversation


@admin.register(DirectConversation)
class DirectConversationAdmin(admin.ModelAdmin):
    """Metadata-only superuser view; message content is never exposed in Django Admin."""

    list_display = ("masked_id", "status", "last_seq", "last_message_at", "created_at")
    exclude = ("participant_low_auth_id", "participant_high_auth_id", "direct_pair_hash")
    readonly_fields = (
        "masked_id",
        "status",
        "last_seq",
        "last_message_at",
        "created_at",
        "updated_at",
    )
    ordering = ("-last_message_at",)

    @admin.display(description="Conversation")
    def masked_id(self, obj: DirectConversation) -> str:
        return f"dc:{str(obj.id)[:8]}"

    def has_module_permission(self, request: HttpRequest) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_view_permission(
        self,
        request: HttpRequest,
        obj: DirectConversation | None = None,
    ) -> bool:
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: DirectConversation | None = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: DirectConversation | None = None,
    ) -> bool:
        return False
