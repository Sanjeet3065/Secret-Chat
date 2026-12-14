"""Validated input serializers for Phase 05 messaging REST endpoints."""

from __future__ import annotations

from rest_framework import serializers


class CreateDirectConversationSerializer(serializers.Serializer):
    """Requires a server-signed recipient_token; explicitly forbids raw user IDs or phones."""

    recipient_token = serializers.CharField(max_length=1024, trim_whitespace=True)

    def validate(self, attrs: dict) -> dict:
        initial = getattr(self, "initial_data", None)
        if isinstance(initial, dict):
            unknown = set(initial.keys()) - {"recipient_token"}
            if unknown:
                raise serializers.ValidationError(
                    "Only 'recipient_token' is permitted; raw user IDs and phones are rejected."
                )
        return attrs


class ConversationPreferencesSerializer(serializers.Serializer):
    is_pinned = serializers.BooleanField(required=False)
    is_archived = serializers.BooleanField(required=False)
    muted_until = serializers.DateTimeField(required=False, allow_null=True)
    clear_mute = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict) -> dict:
        allowed = {"is_pinned", "is_archived", "muted_until", "clear_mute"}
        initial = getattr(self, "initial_data", None)
        if isinstance(initial, dict):
            unknown = set(initial.keys()) - allowed
            if unknown:
                raise serializers.ValidationError("Unsupported conversation preference fields.")
        if not attrs:
            raise serializers.ValidationError("At least one preference field must be provided.")
        return attrs


class SendMessageSerializer(serializers.Serializer):
    content = serializers.CharField(
        trim_whitespace=False, allow_blank=True, required=False, default=""
    )
    client_message_id = serializers.CharField(max_length=64, required=False, allow_blank=False)
    reply_to_message_id = serializers.UUIDField(required=False, allow_null=True)
    attachment_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        max_length=10,
    )
    encryption_version = serializers.IntegerField(
        min_value=0, max_value=1, required=False, default=0
    )
    mls_epoch = serializers.IntegerField(min_value=1, required=False, allow_null=True, default=None)
    sender_device_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    ciphertext_b64 = serializers.CharField(
        trim_whitespace=True, allow_blank=True, required=False, default=""
    )
    is_forwarded = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs: dict) -> dict:
        enc_ver = int(attrs.get("encryption_version") or 0)
        if enc_ver == 0:
            if not (attrs.get("content") or "").strip() and not (attrs.get("attachment_ids") or []):
                raise serializers.ValidationError(
                    "Provide non-empty message content or at least one ready attachment."
                )
        else:
            if attrs.get("content"):
                raise serializers.ValidationError(
                    "Plaintext content must be empty when encryption_version >= 1."
                )
            if not (attrs.get("ciphertext_b64") or "").strip():
                raise serializers.ValidationError(
                    "ciphertext_b64 is required when encryption_version >= 1."
                )
        return attrs


class EditMessageSerializer(serializers.Serializer):
    content = serializers.CharField(
        trim_whitespace=False, allow_blank=True, required=False, default=""
    )
    encryption_version = serializers.IntegerField(
        min_value=0, max_value=1, required=False, default=0
    )
    mls_epoch = serializers.IntegerField(min_value=1, required=False, allow_null=True, default=None)
    sender_device_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    ciphertext_b64 = serializers.CharField(
        trim_whitespace=True, allow_blank=True, required=False, default=""
    )

    def validate(self, attrs: dict) -> dict:
        enc_ver = int(attrs.get("encryption_version") or 0)
        if enc_ver >= 1:
            if attrs.get("content"):
                raise serializers.ValidationError(
                    "Plaintext content must be empty when encryption_version >= 1."
                )
            if not (attrs.get("ciphertext_b64") or "").strip():
                raise serializers.ValidationError(
                    "ciphertext_b64 is required when encryption_version >= 1."
                )
        return attrs


class DeleteMessageSerializer(serializers.Serializer):
    scope = serializers.ChoiceField(choices=["me", "everyone"], default="me")


class ForwardMessageSerializer(serializers.Serializer):
    target_conversation_id = serializers.UUIDField()
    client_message_id = serializers.CharField(max_length=64, required=False, allow_blank=False)


class ReactionMutationSerializer(serializers.Serializer):
    emoji = serializers.CharField(max_length=16, required=False, allow_null=True, allow_blank=True)


class SequenceAckSerializer(serializers.Serializer):
    up_to_seq = serializers.IntegerField(min_value=0, required=False, allow_null=True)
