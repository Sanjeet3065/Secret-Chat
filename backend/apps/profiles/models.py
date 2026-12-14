"""UserProfile model isolated from raw phone numbers and public internal ID exposure."""

from __future__ import annotations

import uuid

from django.db import models


class UserProfile(models.Model):
    class AccountStatus(models.TextChoices):
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        PENDING_DELETE = "pending_delete", "Pending Delete"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auth_user_id = models.UUIDField(unique=True, db_index=True)
    display_name = models.CharField(max_length=64)
    account_status = models.CharField(
        max_length=24,
        choices=AccountStatus.choices,
        default=AccountStatus.ACTIVE,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_profiles"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    account_status__in=["active", "suspended", "pending_delete"]
                ),
                name="chk_user_profile_account_status",
            ),
        ]

    def __str__(self) -> str:
        return self.display_name
