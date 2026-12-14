"""Phase 07 private media & attachment metadata models (zero binary blobs in PostgreSQL)."""

from __future__ import annotations

import uuid

from django.db import models


class MediaAttachment(models.Model):
    """Server-authorized media upload/download metadata backed by private Supabase Storage."""

    class TargetType(models.TextChoices):
        DIRECT_CONVERSATION = "direct_conversation", "Direct Conversation"
        GROUP = "group", "Group Conversation"
        GROUP_PHOTO = "group_photo", "Group Photo"

    class Category(models.TextChoices):
        IMAGE = "image", "Image"
        VIDEO_ATTACHMENT = "video_attachment", "Video Attachment"
        PDF = "pdf", "PDF Document"
        DOCUMENT = "document", "Document"
        AUDIO = "audio", "Audio"
        VOICE = "voice", "Voice Message"
        GROUP_PHOTO = "group_photo", "Group Photo"

    class Status(models.TextChoices):
        PENDING_UPLOAD = "pending_upload", "Pending Upload"
        UPLOADED = "uploaded", "Uploaded"
        PENDING_SCAN = "pending_scan", "Pending Scan"
        READY = "ready", "Ready"
        REJECTED = "rejected", "Rejected"
        FAILED = "failed", "Failed"
        DELETED = "deleted", "Deleted"
        EXPIRED = "expired", "Expired"

    class ScanStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        CLEAN = "clean", "Clean"
        INFECTED = "infected", "Infected"
        FAILED = "failed", "Scan Failed"
        SKIPPED_NO_SCANNER = "skipped_no_scanner", "Skipped (No Scanner Configured)"

    class EncryptionScheme(models.TextChoices):
        SERVER_MANAGED_STORAGE = "server_managed_storage", "Server Managed Storage (Pre-Phase 10)"
        CLIENT_E2EE_AES_GCM = "client_e2ee_aes_gcm", "Client E2EE AES-GCM (Phase 10 Ready)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    uploader_auth_user_id = models.UUIDField(db_index=True)

    target_type = models.CharField(max_length=24, choices=TargetType.choices)
    direct_conversation = models.ForeignKey(
        "messaging.DirectConversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="media_attachments",
    )
    group = models.ForeignKey(
        "groups.GroupConversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="media_attachments",
    )

    direct_message = models.ForeignKey(
        "messaging.DirectMessage",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attachments",
    )
    group_message = models.ForeignKey(
        "groups.GroupMessage",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attachments",
    )

    client_upload_id = models.CharField(max_length=64)

    bucket_name = models.CharField(max_length=64)
    storage_object_key = models.CharField(max_length=255, unique=True)
    thumbnail_bucket = models.CharField(max_length=64, blank=True, default="")
    thumbnail_object_key = models.CharField(max_length=255, null=True, blank=True, unique=True)

    media_category = models.CharField(max_length=24, choices=Category.choices)
    original_filename = models.CharField(max_length=128)
    file_extension = models.CharField(max_length=16)
    declared_mime_type = models.CharField(max_length=128)
    detected_mime_type = models.CharField(max_length=128, blank=True, default="")

    declared_size_bytes = models.BigIntegerField()
    actual_size_bytes = models.BigIntegerField(null=True, blank=True)
    sha256_hex = models.CharField(max_length=64, blank=True, default="")

    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)

    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.PENDING_UPLOAD,
        db_index=True,
    )
    scan_status = models.CharField(
        max_length=24,
        choices=ScanStatus.choices,
        default=ScanStatus.PENDING,
        db_index=True,
    )
    failure_reason = models.CharField(max_length=255, blank=True, default="")
    exif_stripped = models.BooleanField(default=False)

    # Phase 10 E2EE attachment extensibility fields (inactive server-managed in Phase 07)
    encryption_scheme = models.CharField(
        max_length=32,
        choices=EncryptionScheme.choices,
        default=EncryptionScheme.SERVER_MANAGED_STORAGE,
    )
    key_epoch = models.PositiveIntegerField(default=1)
    client_crypto_header = models.JSONField(default=dict, blank=True)

    upload_expires_at = models.DateTimeField(db_index=True)
    uploaded_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "media_attachments"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["uploader_auth_user_id", "client_upload_id"],
                name="uq_media_uploader_client_id",
            ),
            models.CheckConstraint(
                condition=models.Q(declared_size_bytes__gt=0),
                name="chk_media_declared_size_pos",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    target_type="direct_conversation",
                    direct_conversation__isnull=False,
                    group__isnull=True,
                )
                | models.Q(
                    target_type__in=["group", "group_photo"],
                    group__isnull=False,
                    direct_conversation__isnull=True,
                ),
                name="chk_media_target_ref",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=[
                        "pending_upload",
                        "uploaded",
                        "pending_scan",
                        "ready",
                        "rejected",
                        "failed",
                        "deleted",
                        "expired",
                    ]
                ),
                name="chk_media_status",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    scan_status__in=[
                        "pending",
                        "clean",
                        "infected",
                        "failed",
                        "skipped_no_scanner",
                    ]
                ),
                name="chk_media_scan_status",
            ),
        ]
        indexes = [
            models.Index(
                fields=["direct_conversation", "-created_at"],
                name="idx_media_direct_conv",
            ),
            models.Index(
                fields=["group", "-created_at"],
                name="idx_media_group",
            ),
            models.Index(
                fields=["status", "upload_expires_at"],
                name="idx_media_orphan_cleanup",
            ),
        ]

    def __str__(self) -> str:
        return f"media:{str(self.id)[:8]}:{self.media_category}:{self.status}"
