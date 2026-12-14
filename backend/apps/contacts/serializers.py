"""Validated strict serializers for contacts, invitations, blocks, and reports."""

from __future__ import annotations

from rest_framework import serializers


class ContactNicknameUpdateSerializer(serializers.Serializer):
    local_nickname = serializers.CharField(max_length=64, allow_blank=True, required=True)


class CreateContactInvitationSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=64, allow_blank=True, required=False, default="")
    max_uses = serializers.IntegerField(
        min_value=1, max_value=100, required=False, allow_null=True, default=1
    )
    expires_in_hours = serializers.IntegerField(
        min_value=1, max_value=720, required=False, default=72
    )


class RedeemInvitationSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=512, trim_whitespace=True)
    intro_note = serializers.CharField(max_length=160, allow_blank=True, required=False, default="")


class CreateContactRequestSerializer(serializers.Serializer):
    invite_token = serializers.CharField(max_length=512, required=False, allow_blank=False)
    discovery_token = serializers.CharField(max_length=1024, required=False, allow_blank=False)
    intro_note = serializers.CharField(max_length=160, allow_blank=True, required=False, default="")

    def validate(self, attrs: dict) -> dict:
        initial = getattr(self, "initial_data", None)
        if isinstance(initial, dict):
            forbidden = {
                "user_id",
                "auth_user_id",
                "target_user_id",
                "recipient_id",
                "phone",
                "phone_number",
            }
            if any(k in initial for k in forbidden):
                raise serializers.ValidationError(
                    "Raw user IDs and phone numbers are prohibited; "
                    "provide an invite_token or discovery_token."
                )
        if not attrs.get("invite_token") and not attrs.get("discovery_token"):
            raise serializers.ValidationError("Provide invite_token or discovery_token.")
        if attrs.get("invite_token") and attrs.get("discovery_token"):
            raise serializers.ValidationError(
                "Provide either invite_token or discovery_token, not both."
            )
        return attrs


class BlockUserSerializer(serializers.Serializer):
    target_type = serializers.ChoiceField(
        choices=["contact", "contact_request", "direct_conversation", "group_participant"]
    )
    target_id = serializers.UUIDField()
    group_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs: dict) -> dict:
        if attrs.get("target_type") == "group_participant" and not attrs.get("group_id"):
            raise serializers.ValidationError(
                "group_id is required when target_type is group_participant."
            )
        return attrs


class SubmitReportSerializer(serializers.Serializer):
    target_type = serializers.ChoiceField(
        choices=["contact", "contact_request", "direct_conversation", "group_participant"]
    )
    target_id = serializers.UUIDField()
    group_id = serializers.UUIDField(required=False, allow_null=True)
    category = serializers.ChoiceField(
        choices=[
            "spam",
            "harassment",
            "impersonation",
            "abusive_behavior",
            "suspicious_activity",
            "other",
        ]
    )
    description = serializers.CharField(max_length=500, allow_blank=False, trim_whitespace=True)

    def validate(self, attrs: dict) -> dict:
        if attrs.get("target_type") == "group_participant" and not attrs.get("group_id"):
            raise serializers.ValidationError(
                "group_id is required when target_type is group_participant."
            )
        return attrs
