"""Validated strict input serializers for Phase 06 group APIs."""

from __future__ import annotations

from rest_framework import serializers


class CreateGroupSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, allow_blank=False, trim_whitespace=True)
    description = serializers.CharField(
        max_length=300, allow_blank=True, required=False, default=""
    )
    member_contact_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        max_length=200,
    )
    who_can_add_members = serializers.ChoiceField(
        choices=["admins", "all_members"],
        required=False,
        default="admins",
    )
    who_can_edit_info = serializers.ChoiceField(
        choices=["admins", "all_members"],
        required=False,
        default="admins",
    )
    join_approval_required = serializers.BooleanField(required=False, default=True)
    invite_links_enabled = serializers.BooleanField(required=False, default=False)
    max_members = serializers.IntegerField(
        min_value=2, max_value=1024, required=False, allow_null=True
    )

    def validate(self, attrs: dict) -> dict:
        initial = getattr(self, "initial_data", None)
        if isinstance(initial, dict):
            forbidden = {"user_ids", "auth_user_ids", "phones", "member_ids"}
            if any(k in initial for k in forbidden):
                raise serializers.ValidationError(
                    "Raw user IDs and phone numbers are forbidden; supply member_contact_ids."
                )
        return attrs


class UpdateGroupSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, allow_blank=False, required=False)
    description = serializers.CharField(max_length=300, allow_blank=True, required=False)
    who_can_add_members = serializers.ChoiceField(choices=["admins", "all_members"], required=False)
    who_can_edit_info = serializers.ChoiceField(choices=["admins", "all_members"], required=False)
    join_approval_required = serializers.BooleanField(required=False)
    invite_links_enabled = serializers.BooleanField(required=False)

    def validate(self, attrs: dict) -> dict:
        if not attrs:
            raise serializers.ValidationError("At least one field must be provided.")
        return attrs


class AddGroupMembersSerializer(serializers.Serializer):
    contact_ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
        max_length=100,
    )


class LeaveGroupSerializer(serializers.Serializer):
    new_admin_participant_id = serializers.UUIDField(required=False, allow_null=True)


class TransferGroupAdminSerializer(serializers.Serializer):
    target_participant_id = serializers.UUIDField()
    demote_self = serializers.BooleanField(required=False, default=True)


class CreateGroupInvitationSerializer(serializers.Serializer):
    invite_type = serializers.ChoiceField(choices=["link", "qr"], required=False, default="link")
    max_uses = serializers.IntegerField(
        min_value=1, max_value=500, required=False, allow_null=True, default=10
    )
    expires_in_hours = serializers.IntegerField(
        min_value=1, max_value=720, required=False, default=72
    )


class RedeemGroupInvitationSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=512, required=False, allow_blank=False)
    invitation_id = serializers.UUIDField(required=False, allow_null=True)
    note = serializers.CharField(max_length=160, required=False, allow_blank=True, default="")

    def validate(self, attrs: dict) -> dict:
        if not attrs.get("token") and not attrs.get("invitation_id"):
            raise serializers.ValidationError("Provide either 'token' or 'invitation_id'.")
        return attrs


class GroupJoinRequestCreateSerializer(serializers.Serializer):
    invite_token = serializers.CharField(max_length=512, allow_blank=False, trim_whitespace=True)
    note = serializers.CharField(max_length=160, required=False, allow_blank=True, default="")
