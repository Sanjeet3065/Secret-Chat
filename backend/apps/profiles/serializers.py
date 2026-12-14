"""Allowlist serializers for authenticated self profile & status endpoints."""

from __future__ import annotations

import re

from rest_framework import serializers

from apps.profiles.models import UserProfile

_PHONE_LIKE_RE = re.compile(r"^\+?[1-9]\d{6,14}$")


class SelfProfileSerializer(serializers.ModelSerializer):
    """Strict self-profile allowlist: never exposes DB ID, auth_user_id, phone, or phone_hmac."""

    class Meta:
        model = UserProfile
        fields = ("display_name", "account_status", "created_at", "updated_at")
        read_only_fields = ("account_status", "created_at", "updated_at")

    def validate(self, attrs: dict) -> dict:
        unknown_keys = set(getattr(self, "initial_data", {}).keys()) - {"display_name"}
        if unknown_keys:
            raise serializers.ValidationError("Unsupported profile update fields provided.")
        return attrs

    def validate_display_name(self, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("Display name is required.")
        if len(cleaned) > 64:
            raise serializers.ValidationError("Display name must be 64 characters or fewer.")
        if cleaned.startswith("@"):
            raise serializers.ValidationError("Display names do not use @handles.")
        if _PHONE_LIKE_RE.match(re.sub(r"[\s\-().]", "", cleaned)):
            raise serializers.ValidationError("Display name cannot resemble a phone number.")
        return cleaned


class AccountStatusSerializer(serializers.Serializer):
    account_status = serializers.CharField(read_only=True)
    profile_initialized = serializers.BooleanField(read_only=True)
    privacy_configured = serializers.BooleanField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)
