"""Strict allowlist serializer for user privacy preferences."""

from __future__ import annotations

from rest_framework import serializers

from apps.privacy.models import PrivacySettings

ALLOWED_PRIVACY_PATCH_FIELDS = frozenset(
    {
        "group_add_permission",
        "last_seen_visibility",
        "read_receipts_enabled",
        "contact_discovery_enabled",
        "notification_content_visibility",
    }
)


class PrivacySettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrivacySettings
        fields = (
            "group_add_permission",
            "last_seen_visibility",
            "read_receipts_enabled",
            "contact_discovery_enabled",
            "notification_content_visibility",
            "updated_at",
        )
        read_only_fields = ("updated_at",)

    def validate(self, attrs: dict) -> dict:
        initial_data = getattr(self, "initial_data", None)
        if isinstance(initial_data, dict):
            unknown = set(initial_data.keys()) - ALLOWED_PRIVACY_PATCH_FIELDS
            if unknown:
                raise serializers.ValidationError("Unsupported privacy setting keys provided.")
        return attrs
