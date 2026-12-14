"""PrivacySettings model with explicit privacy-first defaults."""

from __future__ import annotations

import uuid

from django.db import models


class PrivacySettings(models.Model):
    class GroupAddPermission(models.TextChoices):
        CONTACTS = "contacts", "Contacts only"
        INVITE_APPROVAL_ONLY = "invite_approval_only", "Invite approval required"
        NOBODY = "nobody", "Nobody"

    class LastSeenVisibility(models.TextChoices):
        EVERYONE = "everyone", "Everyone"
        CONTACTS = "contacts", "Contacts only"
        NOBODY = "nobody", "Nobody"

    class NotificationContentVisibility(models.TextChoices):
        HIDDEN = "hidden", "Content hidden"
        SENDER_ONLY = "sender_only", "Sender display name only"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auth_user_id = models.UUIDField(unique=True, db_index=True)
    group_add_permission = models.CharField(
        max_length=24,
        choices=GroupAddPermission.choices,
        default=GroupAddPermission.INVITE_APPROVAL_ONLY,
    )
    last_seen_visibility = models.CharField(
        max_length=16,
        choices=LastSeenVisibility.choices,
        default=LastSeenVisibility.NOBODY,
    )
    read_receipts_enabled = models.BooleanField(default=False)
    contact_discovery_enabled = models.BooleanField(default=False)
    notification_content_visibility = models.CharField(
        max_length=16,
        choices=NotificationContentVisibility.choices,
        default=NotificationContentVisibility.HIDDEN,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "privacy_settings"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    group_add_permission__in=["contacts", "invite_approval_only", "nobody"]
                ),
                name="chk_privacy_group_add_permission",
            ),
            models.CheckConstraint(
                condition=models.Q(last_seen_visibility__in=["everyone", "contacts", "nobody"]),
                name="chk_privacy_last_seen_visibility",
            ),
            models.CheckConstraint(
                condition=models.Q(notification_content_visibility__in=["hidden", "sender_only"]),
                name="chk_privacy_notification_visibility",
            ),
        ]

    def __str__(self) -> str:
        return f"privacy:{str(self.id)[:8]}"
