"""UserDevice model storing minimal device label and platform metadata only."""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class UserDevice(models.Model):
    class Platform(models.TextChoices):
        WEB = "web", "Web Browser"
        IOS = "ios", "iOS"
        ANDROID = "android", "Android"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auth_user_id = models.UUIDField(db_index=True)
    device_label = models.CharField(max_length=64)
    platform = models.CharField(
        max_length=16,
        choices=Platform.choices,
        default=Platform.WEB,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_active_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "user_devices"
        ordering = ["-last_active_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["auth_user_id", "device_label", "platform"],
                name="uq_user_device_identity",
            ),
        ]
        indexes = [
            models.Index(
                fields=["auth_user_id", "-last_active_at"],
                name="idx_device_user_active",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.device_label} ({self.platform})"
