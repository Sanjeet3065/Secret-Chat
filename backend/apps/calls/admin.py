"""Restricted Django Admin registration for Phase 08/09 audio calls."""

from __future__ import annotations

from django.contrib import admin

from apps.calls.models import AudioCall


@admin.register(AudioCall)
class AudioCallAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "call_scope",
        "media_mode",
        "status",
        "max_participants",
        "duration_seconds",
        "created_at",
    )
    list_filter = ("status", "call_scope", "media_mode")
    readonly_fields = (
        "id",
        "direct_conversation",
        "group_conversation",
        "call_scope",
        "media_mode",
        "max_participants",
        "status",
        "initiated_at",
        "accepted_at",
        "connected_at",
        "ended_at",
        "duration_seconds",
        "end_reason",
    )
    exclude = (
        "livekit_room_name",
        "caller_auth_user_id",
        "callee_auth_user_id",
        "ended_by_auth_user_id",
    )
