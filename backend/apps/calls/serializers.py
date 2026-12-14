"""DRF request validation serializers for Phase 08 & 09 audio calling."""

from __future__ import annotations

from rest_framework import serializers


class InitiateAudioCallSerializer(serializers.Serializer):
    conversation_id = serializers.UUIDField(required=True)
    client_call_id = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=64,
        trim_whitespace=True,
    )
    require_sframe_e2ee = serializers.BooleanField(required=False, allow_null=True, default=None)


class InitiateGroupAudioCallSerializer(serializers.Serializer):
    client_call_id = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=64,
        trim_whitespace=True,
    )
    require_sframe_e2ee = serializers.BooleanField(required=False, allow_null=True, default=None)


class EndAudioCallSerializer(serializers.Serializer):
    reason = serializers.CharField(
        required=False,
        allow_blank=True,
        default="hangup",
        max_length=48,
        trim_whitespace=True,
    )
