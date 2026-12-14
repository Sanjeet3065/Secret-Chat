"""UserSession model storing opaque SHA-256 session references ONLY (zero raw tokens)."""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class UserSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auth_user_id = models.UUIDField(db_index=True)
    session_reference = models.CharField(max_length=64, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_active_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "user_sessions"
        ordering = ["-last_active_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["auth_user_id", "session_reference"],
                name="uq_user_session_ref",
            ),
        ]
        indexes = [
            models.Index(
                fields=["auth_user_id", "revoked_at"],
                name="idx_session_user_revoked",
            ),
        ]

    def __str__(self) -> str:
        return f"session:{str(self.id)[:8]}"
