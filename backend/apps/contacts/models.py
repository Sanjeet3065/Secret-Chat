"""Phase 06 models: consent-based invitations, contact requests, relationships, blocks & reports."""

from __future__ import annotations

import uuid

from django.db import models


class ContactInvitation(models.Model):
    """Revocable, expiring, use-limited consent token for connecting without phone numbers."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    creator_auth_user_id = models.UUIDField(db_index=True)
    token_hash = models.BinaryField(max_length=32, unique=True)
    label = models.CharField(max_length=64, blank=True, default="")
    max_uses = models.PositiveIntegerField(null=True, blank=True, default=1)
    use_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "contact_invitations"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_uses__isnull=True) | models.Q(max_uses__gte=1),
                name="chk_contact_inv_max_uses_pos",
            ),
            models.CheckConstraint(
                condition=models.Q(use_count__gte=0),
                name="chk_contact_inv_use_count_non_neg",
            ),
        ]
        indexes = [
            models.Index(
                fields=["creator_auth_user_id", "-created_at"],
                name="idx_contact_inv_creator",
            ),
        ]

    def __str__(self) -> str:
        return f"contact_invite:{str(self.id)[:8]}"


class ContactRequest(models.Model):
    """Explicit consent gate for adding contacts without unsolicited messaging."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    class Source(models.TextChoices):
        INVITE_LINK = "invite_link", "Invite Link / QR"
        DISCOVERY = "discovery", "Opt-In Display Name Search"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    requester_auth_user_id = models.UUIDField(db_index=True)
    recipient_auth_user_id = models.UUIDField(db_index=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    source = models.CharField(
        max_length=24,
        choices=Source.choices,
        default=Source.INVITE_LINK,
    )
    intro_note = models.CharField(max_length=160, blank=True, default="")
    responded_at = models.DateTimeField(null=True, blank=True)
    cooldown_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "contact_requests"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(requester_auth_user_id=models.F("recipient_auth_user_id")),
                name="chk_contact_req_no_self",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "accepted", "rejected", "cancelled"]),
                name="chk_contact_req_status",
            ),
            models.UniqueConstraint(
                fields=["requester_auth_user_id", "recipient_auth_user_id"],
                condition=models.Q(status="pending"),
                name="uq_contact_req_pending_pair",
            ),
        ]
        indexes = [
            models.Index(
                fields=["recipient_auth_user_id", "status", "-created_at"],
                name="idx_creq_recipient_pending",
            ),
            models.Index(
                fields=["requester_auth_user_id", "status", "-created_at"],
                name="idx_creq_requester_pending",
            ),
        ]

    def __str__(self) -> str:
        return f"contact_req:{str(self.id)[:8]}:{self.status}"


class ContactRelationship(models.Model):
    """Per-owner approved contact edge and private local nickname."""

    class Source(models.TextChoices):
        REQUEST = "request", "Contact Request"
        INVITE_LINK = "invite_link", "Invite Link / QR"
        DISCOVERY = "discovery", "Opt-In Search"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_auth_user_id = models.UUIDField(db_index=True)
    contact_auth_user_id = models.UUIDField(db_index=True)
    local_nickname = models.CharField(max_length=64, blank=True, default="")
    source = models.CharField(
        max_length=24,
        choices=Source.choices,
        default=Source.REQUEST,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "contact_relationships"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(owner_auth_user_id=models.F("contact_auth_user_id")),
                name="chk_contact_rel_no_self",
            ),
            models.UniqueConstraint(
                fields=["owner_auth_user_id", "contact_auth_user_id"],
                name="uq_contact_rel_owner_peer",
            ),
        ]
        indexes = [
            models.Index(
                fields=["owner_auth_user_id", "contact_auth_user_id"],
                name="idx_contact_rel_lookup",
            ),
        ]

    def __str__(self) -> str:
        return f"contact:{str(self.id)[:8]}"


class UserBlock(models.Model):
    """Unidirectional block record enforcing bidirectional server-side communication isolation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    blocker_auth_user_id = models.UUIDField(db_index=True)
    blocked_auth_user_id = models.UUIDField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "user_blocks"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(blocker_auth_user_id=models.F("blocked_auth_user_id")),
                name="chk_user_block_no_self",
            ),
            models.UniqueConstraint(
                fields=["blocker_auth_user_id", "blocked_auth_user_id"],
                name="uq_user_block_pair",
            ),
        ]
        indexes = [
            models.Index(
                fields=["blocked_auth_user_id"],
                name="idx_user_block_target",
            ),
        ]

    def __str__(self) -> str:
        return f"block:{str(self.id)[:8]}"


class UserReport(models.Model):
    """Abuse/harassment report visible strictly to authorized moderation staff."""

    class Category(models.TextChoices):
        SPAM = "spam", "Spam"
        HARASSMENT = "harassment", "Harassment"
        IMPERSONATION = "impersonation", "Impersonation"
        ABUSIVE_BEHAVIOR = "abusive_behavior", "Abusive behavior"
        SUSPICIOUS_ACTIVITY = "suspicious_activity", "Suspicious activity"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        REVIEWING = "reviewing", "Reviewing"
        ACTIONED = "actioned", "Actioned"
        DISMISSED = "dismissed", "Dismissed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reporter_auth_user_id = models.UUIDField(db_index=True)
    reported_auth_user_id = models.UUIDField(db_index=True)
    reported_group_id = models.UUIDField(null=True, blank=True)
    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        default=Category.OTHER,
    )
    description = models.CharField(max_length=500)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_reports"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(reporter_auth_user_id=models.F("reported_auth_user_id")),
                name="chk_user_report_no_self",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    category__in=[
                        "spam",
                        "harassment",
                        "impersonation",
                        "abusive_behavior",
                        "suspicious_activity",
                        "other",
                    ]
                ),
                name="chk_user_report_category",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["open", "reviewing", "actioned", "dismissed"]),
                name="chk_user_report_status",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "-created_at"],
                name="idx_report_status_created",
            ),
            models.Index(
                fields=["reported_auth_user_id", "-created_at"],
                name="idx_report_target_created",
            ),
        ]

    def __str__(self) -> str:
        return f"report:{str(self.id)[:8]}:{self.category}"
