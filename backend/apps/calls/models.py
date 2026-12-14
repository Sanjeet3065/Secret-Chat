"""Phase 08/09 strictly audio-only call models without phone/PII exposure."""

from __future__ import annotations

import uuid

from django.db import models
from django.db.models import F, Q


class AudioCall(models.Model):
    """Authoritative 1:1 or group audio call record linked to conversation scope."""

    class Scope(models.TextChoices):
        INDIVIDUAL = "individual", "Individual"
        GROUP = "group", "Group"

    class MediaMode(models.TextChoices):
        AUDIO_ONLY = "audio_only", "Audio Only"

    class Status(models.TextChoices):
        INITIATED = "initiated", "Initiated"
        RINGING = "ringing", "Ringing"
        ACCEPTED = "accepted", "Accepted"
        ACTIVE = "active", "Active"
        RECONNECTING = "reconnecting", "Reconnecting"
        ENDED = "ended", "Ended"
        REJECTED = "rejected", "Rejected"
        MISSED = "missed", "Missed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    class EncryptionMode(models.TextChoices):
        DTLS_SRTP_TRANSPORT = "dtls_srtp_transport", "DTLS-SRTP Transport"
        SFRAME_E2EE_V1 = "sframe_e2ee_v1", "SFrame Audio E2EE v1"

    ACTIVE_STATUSES = (
        Status.INITIATED,
        Status.RINGING,
        Status.ACCEPTED,
        Status.ACTIVE,
        Status.RECONNECTING,
    )
    TERMINAL_STATUSES = (
        Status.ENDED,
        Status.REJECTED,
        Status.MISSED,
        Status.FAILED,
        Status.CANCELLED,
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    direct_conversation = models.ForeignKey(
        "messaging.DirectConversation",
        on_delete=models.CASCADE,
        related_name="audio_calls",
        null=True,
        blank=True,
    )
    group_conversation = models.ForeignKey(
        "groups.GroupConversation",
        on_delete=models.CASCADE,
        related_name="audio_calls",
        null=True,
        blank=True,
    )
    call_scope = models.CharField(
        max_length=16,
        choices=Scope.choices,
        default=Scope.INDIVIDUAL,
    )
    media_mode = models.CharField(
        max_length=16,
        choices=MediaMode.choices,
        default=MediaMode.AUDIO_ONLY,
    )
    caller_auth_user_id = models.UUIDField(db_index=True)
    callee_auth_user_id = models.UUIDField(db_index=True, null=True, blank=True)
    max_participants = models.PositiveIntegerField(default=2)
    client_call_id = models.CharField(max_length=64, blank=True, default="")
    livekit_room_name = models.CharField(max_length=128, unique=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.RINGING,
        db_index=True,
    )
    encryption_mode = models.CharField(
        max_length=32,
        choices=EncryptionMode.choices,
        default=EncryptionMode.DTLS_SRTP_TRANSPORT,
    )
    sframe_key_epoch = models.PositiveIntegerField(default=0)
    sframe_required = models.BooleanField(default=False)
    initiated_at = models.DateTimeField()
    ringing_at = models.DateTimeField(null=True, blank=True)
    ring_expires_at = models.DateTimeField(db_index=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField(null=True, blank=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    disconnected_seconds = models.PositiveIntegerField(default=0)
    ended_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    ended_by_auth_user_id = models.UUIDField(null=True, blank=True)
    end_reason = models.CharField(max_length=48, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "audio_calls"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(call_scope__in=["individual", "group"]),
                name="chk_audio_call_scope_valid",
            ),
            models.CheckConstraint(
                condition=Q(media_mode="audio_only"),
                name="chk_audio_call_audio_only",
            ),
            models.CheckConstraint(
                condition=(
                    (
                        Q(
                            call_scope="individual",
                            direct_conversation__isnull=False,
                            group_conversation__isnull=True,
                            callee_auth_user_id__isnull=False,
                            max_participants=2,
                        )
                        & ~Q(caller_auth_user_id=F("callee_auth_user_id"))
                    )
                    | Q(
                        call_scope="group",
                        group_conversation__isnull=False,
                        direct_conversation__isnull=True,
                        callee_auth_user_id__isnull=True,
                        max_participants__gte=2,
                        max_participants__lte=50,
                    )
                ),
                name="chk_audio_call_scope_relations",
            ),
            models.CheckConstraint(
                condition=Q(
                    status__in=[
                        "initiated",
                        "ringing",
                        "accepted",
                        "active",
                        "reconnecting",
                        "ended",
                        "rejected",
                        "missed",
                        "failed",
                        "cancelled",
                    ]
                ),
                name="chk_audio_call_valid_status",
            ),
            models.UniqueConstraint(
                fields=["caller_auth_user_id", "client_call_id"],
                condition=Q(client_call_id__gt=""),
                name="uq_audio_call_client_id",
            ),
            models.UniqueConstraint(
                fields=["group_conversation"],
                condition=Q(
                    call_scope="group",
                    status__in=["initiated", "ringing", "accepted", "active", "reconnecting"],
                ),
                name="uq_group_call_one_active",
            ),
        ]
        indexes = [
            models.Index(
                fields=["direct_conversation", "-created_at"],
                name="idx_call_conv_created",
            ),
            models.Index(
                fields=["group_conversation", "-created_at"],
                name="idx_call_grp_created",
            ),
            models.Index(
                fields=["caller_auth_user_id", "-created_at"],
                name="idx_call_caller_created",
            ),
            models.Index(
                fields=["callee_auth_user_id", "-created_at"],
                name="idx_call_callee_created",
            ),
            models.Index(
                fields=["status", "ring_expires_at"],
                name="idx_call_status_ring_exp",
            ),
            models.Index(
                fields=["status", "updated_at"],
                name="idx_call_status_updated",
            ),
        ]

    def __str__(self) -> str:
        return f"audio_call:{str(self.id)[:8]}:{self.status}"


class AudioCallParticipant(models.Model):
    """Per-participant call state and ephemeral per-call LiveKit identity."""

    class Role(models.TextChoices):
        CALLER = "caller", "Caller"
        CALLEE = "callee", "Callee"
        INITIATOR = "initiator", "Initiator"
        MEMBER = "member", "Member"

    class State(models.TextChoices):
        INITIATED = "initiated", "Initiated"
        INVITED = "invited", "Invited"
        RINGING = "ringing", "Ringing"
        JOINED = "joined", "Joined"
        DECLINED = "declined", "Declined"
        MISSED = "missed", "Missed"
        LEFT = "left", "Left"
        REMOVED = "removed", "Removed"
        DISCONNECTED = "disconnected", "Disconnected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    call = models.ForeignKey(
        AudioCall,
        on_delete=models.CASCADE,
        related_name="participants",
    )
    auth_user_id = models.UUIDField(db_index=True)
    role = models.CharField(max_length=16, choices=Role.choices)
    state = models.CharField(
        max_length=16,
        choices=State.choices,
        default=State.RINGING,
    )
    # Ephemeral per-call UUID sent to LiveKit so internal auth_user_id & phone never leave backend.
    livekit_identity = models.UUIDField(default=uuid.uuid4, unique=True)
    is_active = models.BooleanField(default=True, db_index=True)
    joined_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)
    last_token_issued_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "call_participants"
        constraints = [
            models.UniqueConstraint(
                fields=["call", "auth_user_id"],
                name="uq_call_participant_call_user",
            ),
            models.UniqueConstraint(
                fields=["auth_user_id"],
                condition=Q(is_active=True),
                name="uq_call_participant_one_active",
            ),
        ]
        indexes = [
            models.Index(
                fields=["auth_user_id", "-created_at"],
                name="idx_call_part_user_created",
            ),
        ]

    def __str__(self) -> str:
        return f"call_part:{str(self.id)[:8]}:{self.role}"


class AudioCallEvent(models.Model):
    """Append-only call lifecycle event trail (no secrets, phone numbers, or audio data)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    call = models.ForeignKey(
        AudioCall,
        on_delete=models.CASCADE,
        related_name="events",
    )
    actor_auth_user_id = models.UUIDField(null=True, blank=True)
    event_type = models.CharField(max_length=48)
    external_event_id = models.CharField(max_length=96, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "call_events"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["external_event_id"],
                condition=Q(external_event_id__gt=""),
                name="uq_call_event_external_id",
            ),
        ]
        indexes = [
            models.Index(fields=["call", "created_at"], name="idx_call_event_call_ts"),
        ]

    def __str__(self) -> str:
        return f"call_event:{self.event_type}"


class LiveKitPendingCleanup(models.Model):
    """Durable, restart-safe queue for failed LiveKit eviction & room deletion retries."""

    class OperationType(models.TextChoices):
        REMOVE_PARTICIPANT = "remove_participant", "Remove Participant"
        DELETE_ROOM = "delete_room", "Delete Room"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RESOLVED = "resolved", "Resolved"
        EXHAUSTED = "exhausted", "Exhausted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    call = models.ForeignKey(
        AudioCall,
        on_delete=models.CASCADE,
        related_name="pending_cleanups",
    )
    operation_type = models.CharField(
        max_length=24,
        choices=OperationType.choices,
    )
    target_room_name = models.CharField(max_length=128)
    target_livekit_identity = models.UUIDField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    reason = models.CharField(max_length=48, blank=True, default="")
    attempt_count = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=6)
    next_retry_at = models.DateTimeField(db_index=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "call_pending_livekit_cleanups"
        ordering = ["next_retry_at", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(operation_type__in=["remove_participant", "delete_room"]),
                name="chk_pending_lk_op_type",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["pending", "resolved", "exhausted"]),
                name="chk_pending_lk_status",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        operation_type="remove_participant",
                        target_livekit_identity__isnull=False,
                    )
                    | Q(
                        operation_type="delete_room",
                        target_livekit_identity__isnull=True,
                    )
                ),
                name="chk_pending_lk_target_shape",
            ),
            models.UniqueConstraint(
                fields=["operation_type", "target_room_name", "target_livekit_identity"],
                condition=Q(
                    operation_type="remove_participant",
                    status__in=["pending", "exhausted"],
                ),
                name="uq_pending_lk_remove_active",
            ),
            models.UniqueConstraint(
                fields=["operation_type", "target_room_name"],
                condition=Q(
                    operation_type="delete_room",
                    status__in=["pending", "exhausted"],
                ),
                name="uq_pending_lk_delete_active",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "next_retry_at"],
                name="idx_pending_lk_status_due",
            ),
        ]

    def __str__(self) -> str:
        return f"lk_cleanup:{self.operation_type}:{self.status}:{str(self.call_id)[:8]}"
