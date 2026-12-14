"""Phase 05 direct one-to-one messaging models without phone-number or PII columns."""

from __future__ import annotations

import hashlib
import uuid

from django.db import models


def canonical_uuid_pair(first_id: uuid.UUID, second_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """Return ordered `(low_uuid, high_uuid)` pair for symmetric deduplication."""
    if first_id < second_id:
        return first_id, second_id
    return second_id, first_id


def compute_direct_pair_hash(first_id: uuid.UUID, second_id: uuid.UUID) -> bytes:
    """Compute canonical 32-byte pair hash independent of argument order."""
    low_id, high_id = canonical_uuid_pair(first_id, second_id)
    return hashlib.sha256(f"{low_id}:{high_id}".encode()).digest()


class DirectConversationAuthorization(models.Model):
    """Explicit pair-level permission allowing two users to open a 1:1 conversation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_low_auth_id = models.UUIDField(db_index=True)
    user_high_auth_id = models.UUIDField(db_index=True)
    pair_hash = models.BinaryField(max_length=32, unique=True)
    granted_by_auth_id = models.UUIDField(null=True, blank=True)
    source = models.CharField(max_length=24, default="direct_grant")
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "direct_conversation_authorizations"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(user_low_auth_id__lt=models.F("user_high_auth_id")),
                name="chk_conv_auth_pair_ordered",
            ),
            models.UniqueConstraint(
                fields=["user_low_auth_id", "user_high_auth_id"],
                name="uq_conv_auth_pair",
            ),
        ]

    def __str__(self) -> str:
        return f"conv_auth:{str(self.id)[:8]}"


class DirectConversation(models.Model):
    """Canonical one-to-one conversation owning monotonic server sequence numbers."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CLOSED = "closed", "Closed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    participant_low_auth_id = models.UUIDField(db_index=True)
    participant_high_auth_id = models.UUIDField(db_index=True)
    direct_pair_hash = models.BinaryField(max_length=32, unique=True)
    last_seq = models.BigIntegerField(default=0)
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)
    e2ee_enabled = models.BooleanField(default=False)
    current_mls_epoch = models.BigIntegerField(default=0)
    mls_rekey_required = models.BooleanField(default=False)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        db_table = "direct_conversations"
        ordering = ["-last_message_at", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    participant_low_auth_id__lt=models.F("participant_high_auth_id")
                ),
                name="chk_direct_conv_pair_ordered",
            ),
            models.CheckConstraint(
                condition=models.Q(last_seq__gte=0),
                name="chk_direct_conv_last_seq_non_neg",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "closed"]),
                name="chk_direct_conv_status",
            ),
            models.UniqueConstraint(
                fields=["participant_low_auth_id", "participant_high_auth_id"],
                name="uq_direct_conv_pair",
            ),
        ]
        indexes = [
            models.Index(
                fields=["-last_message_at", "-created_at"],
                name="idx_dc_recent_activity",
            ),
        ]

    def __str__(self) -> str:
        return f"direct_conv:{str(self.id)[:8]}"


class ConversationParticipant(models.Model):
    """Per-user thread membership, delivery/read cursors, and inbox preferences."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        DirectConversation,
        on_delete=models.CASCADE,
        related_name="participants",
    )
    user_auth_user_id = models.UUIDField(db_index=True)
    last_delivered_seq = models.BigIntegerField(default=0)
    last_read_seq = models.BigIntegerField(default=0)
    is_pinned = models.BooleanField(default=False)
    pinned_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    muted_until = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "conversation_participants"
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "user_auth_user_id"],
                name="uq_conv_participant_user",
            ),
            models.CheckConstraint(
                condition=models.Q(last_delivered_seq__gte=0),
                name="chk_cp_delivered_seq_non_neg",
            ),
            models.CheckConstraint(
                condition=models.Q(last_read_seq__gte=0),
                name="chk_cp_read_seq_non_neg",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user_auth_user_id", "archived_at", "is_pinned"],
                name="idx_cp_user_inbox",
            ),
            models.Index(
                fields=["conversation", "user_auth_user_id"],
                name="idx_cp_conv_user",
            ),
        ]

    def __str__(self) -> str:
        return f"participant:{str(self.id)[:8]}"


class DirectMessage(models.Model):
    """Persisted, sequence-ordered, idempotent one-to-one message."""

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
    conversation = models.ForeignKey(
        DirectConversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    seq_num = models.BigIntegerField()
    sender_auth_user_id = models.UUIDField(db_index=True)
    sender_participant = models.ForeignKey(
        ConversationParticipant,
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
    is_forwarded = models.BooleanField(default=False)
    edit_count = models.PositiveSmallIntegerField(default=0)
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_for_everyone_at = models.DateTimeField(null=True, blank=True)
    deleted_by_auth_user_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "direct_messages"
        ordering = ["seq_num"]
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "seq_num"],
                name="uq_direct_msg_conv_seq",
            ),
            models.UniqueConstraint(
                fields=["conversation", "sender_auth_user_id", "client_message_id"],
                name="uq_direct_msg_idempotency",
            ),
            models.CheckConstraint(
                condition=models.Q(seq_num__gte=1),
                name="chk_direct_msg_seq_pos",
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
                name="chk_direct_msg_e2ee_shape",
            ),
        ]
        indexes = [
            models.Index(
                fields=["conversation", "-seq_num"],
                name="idx_direct_msg_conv_seq_desc",
            ),
            models.Index(
                fields=["conversation", "seq_num"],
                name="idx_direct_msg_conv_seq_asc",
            ),
        ]

    def __str__(self) -> str:
        return f"msg:{self.conversation_id}:{self.seq_num}"


class MessageUserHide(models.Model):
    """Per-user 'Delete for me' visibility record synced across caller devices."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(
        DirectMessage,
        on_delete=models.CASCADE,
        related_name="hidden_for_users",
    )
    user_auth_user_id = models.UUIDField(db_index=True)
    hidden_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "message_user_hides"
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user_auth_user_id"],
                name="uq_msg_hide_user",
            ),
        ]
        indexes = [
            models.Index(
                fields=["user_auth_user_id", "message"],
                name="idx_msg_hide_user_msg",
            ),
        ]


class MessageReceipt(models.Model):
    """Per-message delivery and read timestamps owned strictly by the recipient."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        DirectConversation,
        on_delete=models.CASCADE,
        related_name="receipts",
    )
    message = models.ForeignKey(
        DirectMessage,
        on_delete=models.CASCADE,
        related_name="receipts",
    )
    recipient_auth_user_id = models.UUIDField(db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "message_receipts"
        constraints = [
            models.UniqueConstraint(
                fields=["message", "recipient_auth_user_id"],
                name="uq_msg_receipt_recipient",
            ),
        ]
        indexes = [
            models.Index(
                fields=["conversation", "recipient_auth_user_id", "seen_at"],
                name="idx_rcpt_conv_recip_seen",
            ),
            models.Index(
                fields=["conversation", "recipient_auth_user_id", "delivered_at"],
                name="idx_rcpt_conv_recip_deliv",
            ),
        ]


class MessageReaction(models.Model):
    """Validated per-user emoji reaction on a direct message."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(
        DirectMessage,
        on_delete=models.CASCADE,
        related_name="reactions",
    )
    user_auth_user_id = models.UUIDField(db_index=True)
    participant = models.ForeignKey(
        ConversationParticipant,
        on_delete=models.CASCADE,
        related_name="reactions",
    )
    emoji = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "message_reactions"
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user_auth_user_id"],
                name="uq_msg_reaction_user",
            ),
        ]
        indexes = [
            models.Index(
                fields=["message", "created_at"],
                name="idx_msg_reaction_msg",
            ),
        ]
