"""Validated DRF serializers for Phase 07 media upload sessions, downloads & group photos."""

from __future__ import annotations

from rest_framework import serializers

from apps.media.models import MediaAttachment


class CreateUploadSessionSerializer(serializers.Serializer):
    target_type = serializers.ChoiceField(choices=MediaAttachment.TargetType.values)
    target_id = serializers.UUIDField()
    media_category = serializers.ChoiceField(choices=MediaAttachment.Category.values)
    filename = serializers.CharField(
        max_length=256,
        required=False,
        allow_blank=True,
        default="encrypted.bin",
        trim_whitespace=True,
    )
    declared_mime_type = serializers.CharField(
        max_length=128,
        required=False,
        allow_blank=True,
        default="application/octet-stream",
        trim_whitespace=True,
    )
    size_bytes = serializers.IntegerField(min_value=1, max_value=50 * 1024 * 1024)
    client_upload_id = serializers.CharField(
        max_length=64, required=False, allow_blank=True, default=""
    )
    duration_ms = serializers.IntegerField(
        min_value=0, max_value=86_400_000, required=False, allow_null=True, default=None
    )
    encryption_scheme = serializers.ChoiceField(
        choices=MediaAttachment.EncryptionScheme.values,
        required=False,
        default=MediaAttachment.EncryptionScheme.SERVER_MANAGED_STORAGE,
    )
    ciphertext_sha256 = serializers.RegexField(
        r"^[0-9a-fA-F]{64}$",
        required=False,
        allow_blank=True,
        default="",
    )
    has_encrypted_thumbnail = serializers.BooleanField(required=False, default=False)
    thumbnail_size_bytes = serializers.IntegerField(
        min_value=28,
        max_value=2 * 1024 * 1024,
        required=False,
        allow_null=True,
        default=None,
    )
    exif_stripped = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs: dict) -> dict:
        enc_scheme = attrs.get(
            "encryption_scheme",
            MediaAttachment.EncryptionScheme.SERVER_MANAGED_STORAGE,
        )
        if (
            attrs["target_type"] == MediaAttachment.TargetType.GROUP_PHOTO
            and attrs["media_category"] != MediaAttachment.Category.GROUP_PHOTO
        ):
            raise serializers.ValidationError(
                "group_photo uploads must use media_category='group_photo'."
            )
        if (
            attrs["target_type"] != MediaAttachment.TargetType.GROUP_PHOTO
            and attrs["media_category"] == MediaAttachment.Category.GROUP_PHOTO
        ):
            raise serializers.ValidationError(
                "media_category='group_photo' is only valid for target_type='group_photo'."
            )
        if enc_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM:
            if attrs["target_type"] == MediaAttachment.TargetType.GROUP_PHOTO:
                raise serializers.ValidationError(
                    "Group avatar photos remain server-managed; E2EE is for message attachments."
                )
            if not (attrs.get("ciphertext_sha256") or "").strip():
                raise serializers.ValidationError(
                    "ciphertext_sha256 is required for client_e2ee_aes_gcm uploads."
                )
            if int(attrs["size_bytes"]) < 28:
                raise serializers.ValidationError(
                    "Encrypted blob size must include AES-GCM IV and authentication tag."
                )
        else:
            if not (attrs.get("filename") or "").strip():
                raise serializers.ValidationError("filename is required.")
            if not (attrs.get("declared_mime_type") or "").strip():
                raise serializers.ValidationError("declared_mime_type is required.")
        initial = getattr(self, "initial_data", None)
        if isinstance(initial, dict):
            forbidden = {"storage_object_key", "bucket_name", "uploader_auth_user_id", "public_url"}
            if any(k in initial for k in forbidden):
                raise serializers.ValidationError(
                    "Storage paths and uploader identifiers are server-assigned only."
                )
        return attrs
