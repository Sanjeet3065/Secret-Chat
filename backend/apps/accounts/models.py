"""Private identity mapping and sanitized security audit event models."""

from __future__ import annotations

import uuid

from django.db import models


class PrivateIdentityMapping(models.Model):
    """
    Maps Supabase auth_user_id to keyed HMAC-SHA256 digest of E.164 phone number.
    Never exposes raw phone numbers, never stores PEPPER in DB, and never allows
    access through ordinary profile, privacy, device, or session APIs.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auth_user_id = models.UUIDField(unique=True, db_index=True)
    phone_hmac = models.BinaryField(max_length=32, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "private_identity_mappings"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"identity_mapping:{str(self.id)[:8]}"


class AuditEvent(models.Model):
    """Non-PII security and lifecycle audit events."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_auth_user_id = models.UUIDField(db_index=True)
    event_type = models.CharField(max_length=64, db_index=True)
    event_reference = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "audit_events"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["actor_auth_user_id", "-created_at"],
                name="idx_audit_actor_created",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_type}:{self.event_reference}"
