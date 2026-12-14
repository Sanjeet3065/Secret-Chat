"""Phase 06 group chat models preserving ordinary roster privacy & Phase 10 epochs."""

from __future__ import annotations

import uuid

from django.db import models


class GroupConversation(models.Model):
    """Consent-gated group conversation with monotonic seq_num and privacy-first defaults."""

    class PermissionScope(models.TextChoices):
        ADMINS = "admins", "Admins only"
        ALL_MEMBERS = "all_members", "All members"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=300, blank=True, default="")
    who_can_add_members = models.CharField(
        max_length=16,
        choices=PermissionScope.choices,
        default=PermissionScope.ADMINS,
    )
    who_can_edit_info = models.CharField(
        max_length=16,
        choices=PermissionScope.choices,
        default=PermissionScope.ADMINS,
    )
    join_approval_required = models.BooleanField(default=True)
    invite_links_enabled = models.BooleanField(default=False)
    max_members = models.PositiveIntegerField(default=256)
    current_key_epoch = models.PositiveIntegerField(default=1)
    e2ee_enabled = models.BooleanField(default=False)
    current_mls_epoch = models.BigIntegerField(default=0)
    mls_rekey_required = models.BooleanField(default=False)
    photo_attachment = models.OneToOneField(
        "media.MediaAttachment",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="active_photo_for_group",
    )
    photo_updated_at = models.DateTimeField(null=True, blank=True)
    last_seq = models.BigIntegerField(default=0)
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        db_table = "group_conversations"
        ordering = ["-last_message_at", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(who_can_add_members__in=["admins", "all_members"]),
                name="chk_grp_who_add",
            ),
            models.CheckConstraint(
                condition=models.Q(who_can_edit_info__in=["admins", "all_members"]),
                name="chk_grp_who_edit",
            ),
            models.CheckConstraint(
                condition=models.Q(max_members__gte=2) & models.Q(max_members__lte=1024),
                name="chk_grp_max_members",
            ),
            models.CheckConstraint(
                condition=models.Q(current_key_epoch__gte=1),
                name="chk_grp_epoch_pos",
            ),
            models.CheckConstraint(
                condition=models.Q(last_seq__gte=0),
                name="chk_grp_last_seq_non_neg",
            ),
        ]
        indexes = [
            models.Index(
                fields=["is_deleted", "-last_message_at"],
                name="idx_grp_active_activity",
            ),
        ]

    def __str__(self) -> str:
        return f"group:{str(self.id)[:8]}"


class GroupParticipant(models.Model):
    """Per-user group membership, opaque scoped handle `id`, role, status & inbox state."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        LEFT = "left", "Left"
        REMOVED = "removed", "Removed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        GroupConversation,
        on_delete=models.CASCADE,
        related_name="participants",
    )
    user_auth_user_id = models.UUIDField(db_index=True)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    joined_epoch = models.PositiveIntegerField(default=1)
    min_visible_seq = models.BigIntegerField(default=0)
    last_delivered_seq = models.BigIntegerField(default=0)
    last_read_seq = models.BigIntegerField(default=0)
    is_pinned = models.BooleanField(default=False)
    pinned_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    muted_until = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)
    left_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "group_participants"
        constraints = [
            models.UniqueConstraint(
                fields=["group", "user_auth_user_id"],
                name="uq_group_participant_user",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["admin", "member"]),
                name="chk_gp_role",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "left", "removed"]),
                name="chk_gp_status",
            ),
            models.CheckConstraint(
                condition=models.Q(min_visible_seq__gte=0),
                name="chk_gp_min_vis_seq",
            ),
            models.CheckConstraint(
                condition=models.Q(last_delivered_seq__gte=0),
                name="chk_gp_deliv_seq",
            ),
            models.CheckConstraint(
                condition=models.Q(last_read_seq__gte=0),
                name="chk_gp_read_seq",
            ),
        ]
        indexes = [
            models.Index(fields=["group", "status"], name="idx_gp_group_status"),
            models.Index(
                fields=["user_auth_user_id", "status", "archived_at"],
                name="idx_gp_user_inbox",
            ),
        ]

    def __str__(self) -> str:
        return f"gp:{str(self.id)[:8]}:{self.status}"


class GroupInvitation(models.Model):
    """Revocable hashed group invite links, QR tokens, or direct contact invitations."""

    class InviteType(models.TextChoices):
        LINK = "link", "Invite Link"
        QR = "qr", "QR Code"
        DIRECT = "direct", "Direct Contact Invite"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        GroupConversation,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    created_by_auth_user_id = models.UUIDField(db_index=True)
    invite_type = models.CharField(
        max_length=16, choices=InviteType.choices, default=InviteType.LINK
    )
    token_hash = models.BinaryField(max_length=32, unique=True, null=True, blank=True)
    target_auth_user_id = models.UUIDField(null=True, blank=True, db_index=True)
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    use_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "group_invitations"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(invite_type__in=["link", "qr", "direct"]),
                name="chk_grp_inv_type",
            ),
            models.CheckConstraint(
                condition=models.Q(max_uses__isnull=True) | models.Q(max_uses__gte=1),
                name="chk_grp_inv_max_uses",
            ),
            models.CheckConstraint(
                condition=models.Q(use_count__gte=0),
                name="chk_grp_inv_use_count",
            ),
        ]
        indexes = [
            models.Index(fields=["group", "revoked_at"], name="idx_grp_inv_group_active"),
            models.Index(
                fields=["target_auth_user_id", "revoked_at", "accepted_at"],
                name="idx_grp_inv_direct_target",
            ),
        ]

    def __str__(self) -> str:
        return f"grp_inv:{str(self.id)[:8]}"


class GroupJoinRequest(models.Model):
    """Pending join approval queue when group requires admin sign-off."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        GroupConversation,
        on_delete=models.CASCADE,
        related_name="join_requests",
    )
    requester_auth_user_id = models.UUIDField(db_index=True)
    via_invitation = models.ForeignKey(
        GroupInvitation,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="join_requests",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    reviewed_by_auth_user_id = models.UUIDField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=160, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "group_join_requests"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "approved", "rejected"]),
                name="chk_grp_join_req_status",
            ),
            models.UniqueConstraint(
                fields=["group", "requester_auth_user_id"],
                condition=models.Q(status="pending"),
                name="uq_grp_join_req_pending",
            ),
        ]
        indexes = [
            models.Index(
                fields=["group", "status", "-created_at"],
                name="idx_grp_join_req_queue",
            ),
        ]


class GroupMessage(models.Model):
    """Persisted, sequence-ordered, idempotent group message (transport TLS; Phase 10 E2EE)."""

    class MessageType(models.TextChoices):
        TEXT = "text", "Text"
        IMAGE = "image", "Image"
        VIDEO_ATTACHMENT = "video_attachment", "Video Attachment"
        PDF = "pdf", "PDF"
        DOCUMENT = "document", "Document"
        AUDIO = "audio", "Audio"
        VOICE = "voice", "Voice Message"
        MEDIA = "media", "Media Bundle"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        GroupConversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    seq_num = models.BigIntegerField()
    sender_auth_user_id = models.UUIDField(db_index=True)
    sender_participant = models.ForeignKey(
        GroupParticipant,
        on_delete=models.PROTECT,
        related_name="sent_messages",
    )
    sender_session_ref = models.CharField(max_length=64, blank=True, default="")
    client_message_id = models.CharField(max_length=64)
    message_type = models.CharField(
        max_length=24,
        choices=MessageType.choices,
        default=MessageType.TEXT,
    )
    key_epoch = models.PositiveIntegerField(default=1)
    encryption_version = models.PositiveSmallIntegerField(default=0)
    mls_epoch = models.BigIntegerField(null=True, blank=True)
    sender_device_id = models.UUIDField(null=True, blank=True, db_index=True)
    ciphertext_b64 = models.TextField(blank=True, default="")
    content = models.TextField(blank=True, default="")
    reply_to_message = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="replies",
    )
    edit_count = models.PositiveSmallIntegerField(default=0)
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_for_everyone_at = models.DateTimeField(null=True, blank=True)
    deleted_by_auth_user_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "group_messages"
        ordering = ["seq_num"]
        constraints = [
            models.UniqueConstraint(
                fields=["group", "seq_num"],
                name="uq_grp_msg_conv_seq",
            ),
            models.UniqueConstraint(
                fields=["group", "sender_auth_user_id", "client_message_id"],
                name="uq_grp_msg_idempotency",
            ),
            models.CheckConstraint(
                condition=models.Q(seq_num__gte=1),
                name="chk_grp_msg_seq_pos",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(encryption_version=0)
                    | (
                        models.Q(encryption_version__gte=1, content="")
                        & (
                            models.Q(ciphertext_b64__gt="")
                            | models.Q(deleted_for_everyone_at__isnull=False)
                        )
                    )
                ),
                name="chk_grp_msg_e2ee_shape",
            ),
        ]
        indexes = [
            models.Index(fields=["group", "-seq_num"], name="idx_grp_msg_seq_desc"),
            models.Index(fields=["group", "seq_num"], name="idx_grp_msg_seq_asc"),
        ]

    def __str__(self) -> str:
        return f"gmsg:{self.group_id}:{self.seq_num}"


class GroupMessageUserHide(models.Model):
    """Per-member 'Delete for me' hide pointer synced across devices."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(
        GroupMessage,
        on_delete=models.CASCADE,
        related_name="hidden_for_users",
    )
    user_auth_user_id = models.UUIDField(db_index=True)
    hidden_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "group_message_user_hides"
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user_auth_user_id"],
                name="uq_grp_msg_hide_user",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user_auth_user_id", "message"],
                name="idx_grp_msg_hide_user_msg",
            ),
        ]


class GroupMessageReceipt(models.Model):
    """Per-recipient delivery and seen records aggregated safely without exposing peer IDs."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        GroupConversation,
        on_delete=models.CASCADE,
        related_name="receipts",
    )
    message = models.ForeignKey(
        GroupMessage,
        on_delete=models.CASCADE,
        related_name="receipts",
    )
    recipient_auth_user_id = models.UUIDField(db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "group_message_receipts"
        constraints = [
            models.UniqueConstraint(
                fields=["message", "recipient_auth_user_id"],
                name="uq_grp_msg_receipt_recip",
            ),
        ]
        indexes = [
            models.Index(
                fields=["group", "recipient_auth_user_id", "seen_at"],
                name="idx_grp_rcpt_seen",
            ),
            models.Index(
                fields=["group", "recipient_auth_user_id", "delivered_at"],
                name="idx_grp_rcpt_deliv",
            ),
        ]


class GroupMessageReaction(models.Model):
    """Validated per-member reaction on a visible group message."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(
        GroupMessage,
        on_delete=models.CASCADE,
        related_name="reactions",
    )
    user_auth_user_id = models.UUIDField(db_index=True)
    participant = models.ForeignKey(
        GroupParticipant,
        on_delete=models.CASCADE,
        related_name="reactions",
    )
    emoji = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "group_message_reactions"
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user_auth_user_id"],
                name="uq_grp_msg_reaction_user",
            ),
        ]
        indexes = [
            models.Index(fields=["message", "created_at"], name="idx_grp_reaction_msg"),
        ]


class GroupMembershipAuditEvent(models.Model):
    """Append-only group membership/admin security audit event log (never shown to members)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        GroupConversation,
        on_delete=models.CASCADE,
        related_name="audit_events",
    )
    actor_auth_user_id = models.UUIDField(db_index=True)
    subject_participant_id = models.UUIDField(null=True, blank=True)
    event_type = models.CharField(max_length=64, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "group_membership_audit_events"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["group", "-created_at"], name="idx_grp_audit_created"),
        ]
