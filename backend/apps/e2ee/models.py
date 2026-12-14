"""Phase 10 E2EE public key registry, MLS Delivery Service state, & verification models."""

from __future__ import annotations

import uuid

from django.db import models
from django.db.models import F, Q


class E2eeDeviceKey(models.Model):
    """Per-device public cryptographic identity & signing key (NEVER stores private keys)."""

    class Ciphersuite(models.TextChoices):
        MLS_128_DHKEMP256_AES128GCM_SHA256_P256 = (
            "MLS_128_DHKEMP256_AES128GCM_SHA256_P256",
            "MLS-128-P256-AES128GCM",
        )
        MLS_128_DHKEMX25519_AES128GCM_SHA256_Ed25519 = (
            "MLS_128_DHKEMX25519_AES128GCM_SHA256_Ed25519",
            "MLS-128-X25519-Ed25519",
        )

    class TrustState(models.TextChoices):
        ACTIVE = "active", "Active"
        PENDING_APPROVAL = "pending_approval", "Pending Approval"
        REVOKED = "revoked", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.OneToOneField(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="e2ee_key",
    )
    auth_user_id = models.UUIDField(db_index=True)
    ciphersuite = models.CharField(
        max_length=64,
        choices=Ciphersuite.choices,
        default=Ciphersuite.MLS_128_DHKEMP256_AES128GCM_SHA256_P256,
    )
    identity_public_key_b64 = models.TextField()
    signing_public_key_b64 = models.TextField()
    proof_signature_b64 = models.TextField()
    identity_fingerprint_sha256 = models.CharField(max_length=64, db_index=True)
    key_version = models.PositiveIntegerField(default=1)
    trust_state = models.CharField(
        max_length=24,
        choices=TrustState.choices,
        default=TrustState.ACTIVE,
        db_index=True,
    )
    approved_by_device = models.ForeignKey(
        "devices.UserDevice",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_e2ee_keys",
    )
    endorsed_by_device = models.ForeignKey(
        "devices.UserDevice",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="endorsed_e2ee_keys",
    )
    endorsement_signature_b64 = models.TextField(blank=True, default="")
    approved_at = models.DateTimeField(null=True, blank=True)
    rotated_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "e2ee_device_keys"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(trust_state__in=["active", "pending_approval", "revoked"]),
                name="chk_e2ee_dev_trust_state",
            ),
            models.CheckConstraint(
                condition=Q(key_version__gte=1),
                name="chk_e2ee_dev_key_ver_pos",
            ),
        ]
        indexes = [
            models.Index(fields=["auth_user_id", "trust_state"], name="idx_e2ee_dev_user_state"),
        ]

    def __str__(self) -> str:
        return f"e2ee_dev:{str(self.device_id)[:8]}:{self.trust_state}"


class E2eeKeyPackage(models.Model):
    """Single-use public MLS KeyPackage uploaded by a device for asynchronous Welcome creation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device_key = models.ForeignKey(
        E2eeDeviceKey,
        on_delete=models.CASCADE,
        related_name="key_packages",
    )
    device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="e2ee_key_packages",
    )
    auth_user_id = models.UUIDField(db_index=True)
    ciphersuite = models.CharField(max_length=64)
    package_hash_sha256 = models.CharField(max_length=64, unique=True)
    key_package_b64 = models.TextField()
    is_last_resort = models.BooleanField(default=False)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    consumed_by_auth_user_id = models.UUIDField(null=True, blank=True)
    reserved_at = models.DateTimeField(null=True, blank=True, db_index=True)
    reserved_by_auth_user_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "e2ee_key_packages"
        ordering = ["created_at"]
        indexes = [
            models.Index(
                fields=["device", "consumed_at", "expires_at"],
                name="idx_e2ee_kp_avail",
            ),
            models.Index(
                fields=["device", "consumed_at", "reserved_at", "expires_at"],
                name="idx_e2ee_kp_avail_res",
            ),
        ]

    def __str__(self) -> str:
        return f"kp:{self.package_hash_sha256[:10]}"


class E2eeMlsCommit(models.Model):
    """Strictly serialized RFC 9420 MLS Commit advancing conversation/group epoch."""

    class TargetType(models.TextChoices):
        DIRECT_CONVERSATION = "direct_conversation", "Direct Conversation"
        GROUP = "group", "Group"

    class CommitKind(models.TextChoices):
        INIT = "init", "Init"
        ADD = "add", "Add"
        REMOVE = "remove", "Remove"
        UPDATE = "update", "Update"
        COMMIT = "commit", "Commit"
        REBOOTSTRAP = "rebootstrap", "Rebootstrap"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    target_type = models.CharField(max_length=24, choices=TargetType.choices)
    direct_conversation = models.ForeignKey(
        "messaging.DirectConversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="e2ee_commits",
    )
    group = models.ForeignKey(
        "groups.GroupConversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="e2ee_commits",
    )
    epoch = models.BigIntegerField()
    membership_epoch = models.PositiveIntegerField(default=1)
    commit_kind = models.CharField(
        max_length=16, choices=CommitKind.choices, default=CommitKind.COMMIT
    )
    sender_auth_user_id = models.UUIDField(db_index=True)
    sender_device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.PROTECT,
        related_name="sent_mls_commits",
    )
    commit_b64 = models.TextField()
    ratchet_tree_b64 = models.TextField(blank=True, default="")
    epoch_credentials_json = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "e2ee_mls_commits"
        ordering = ["epoch"]
        constraints = [
            models.CheckConstraint(condition=Q(epoch__gte=1), name="chk_e2ee_commit_epoch_pos"),
            models.CheckConstraint(
                condition=(
                    Q(
                        target_type="direct_conversation",
                        direct_conversation__isnull=False,
                        group__isnull=True,
                    )
                    | Q(
                        target_type="group",
                        group__isnull=False,
                        direct_conversation__isnull=True,
                    )
                ),
                name="chk_e2ee_commit_target_ref",
            ),
            models.UniqueConstraint(
                fields=["direct_conversation", "epoch"],
                condition=Q(target_type="direct_conversation", direct_conversation__isnull=False),
                name="uq_e2ee_commit_direct_epoch",
            ),
            models.UniqueConstraint(
                fields=["group", "epoch"],
                condition=Q(target_type="group", group__isnull=False),
                name="uq_e2ee_commit_group_epoch",
            ),
        ]
        indexes = [
            models.Index(fields=["direct_conversation", "epoch"], name="idx_e2ee_cmt_dc_ep"),
            models.Index(fields=["group", "epoch"], name="idx_e2ee_cmt_grp_ep"),
        ]

    def __str__(self) -> str:
        return f"mls_commit:{self.target_type}:ep{self.epoch}"


class E2eeMlsWelcome(models.Model):
    """Encrypted MLS Welcome delivered per authorized device leaf."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    commit = models.ForeignKey(
        E2eeMlsCommit,
        on_delete=models.CASCADE,
        related_name="welcomes",
    )
    recipient_auth_user_id = models.UUIDField(db_index=True)
    recipient_device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="mls_welcomes",
    )
    target_type = models.CharField(
        max_length=24, choices=E2eeMlsCommit.TargetType.choices
    )
    direct_conversation = models.ForeignKey(
        "messaging.DirectConversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="e2ee_welcomes",
    )
    group = models.ForeignKey(
        "groups.GroupConversation",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="e2ee_welcomes",
    )
    epoch = models.BigIntegerField()
    welcome_b64 = models.TextField()
    ratchet_tree_b64 = models.TextField(blank=True, default="")
    acknowledged_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "e2ee_mls_welcomes"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["commit", "recipient_device"],
                name="uq_e2ee_welcome_commit_device",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        target_type="direct_conversation",
                        direct_conversation__isnull=False,
                        group__isnull=True,
                    )
                    | Q(
                        target_type="group",
                        group__isnull=False,
                        direct_conversation__isnull=True,
                    )
                ),
                name="chk_e2ee_welcome_target_ref",
            ),
        ]
        indexes = [
            models.Index(
                fields=["recipient_device", "acknowledged_at"],
                name="idx_e2ee_wlc_dev_pending",
            ),
        ]


class E2eePeerVerification(models.Model):
    """Per-user explicit peer safety verification & identity-change pin record."""

    class VerificationState(models.TextChoices):
        UNVERIFIED = "unverified", "Unverified"
        VERIFIED = "verified", "Verified"
        IDENTITY_CHANGED = "identity_changed", "Identity Changed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_auth_user_id = models.UUIDField(db_index=True)
    peer_auth_user_id = models.UUIDField(db_index=True)
    pinned_identity_fingerprint_sha256 = models.CharField(max_length=64)
    verification_state = models.CharField(
        max_length=24,
        choices=VerificationState.choices,
        default=VerificationState.UNVERIFIED,
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "e2ee_peer_verifications"
        constraints = [
            models.UniqueConstraint(
                fields=["owner_auth_user_id", "peer_auth_user_id"],
                name="uq_e2ee_peer_verify",
            ),
            models.CheckConstraint(
                condition=~Q(owner_auth_user_id=F("peer_auth_user_id")),
                name="chk_e2ee_verify_no_self",
            ),
        ]


class E2eeDeviceProvisionEnvelope(models.Model):
    """Client-encrypted provisioning envelope transferred from an active device to a new device."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_auth_user_id = models.UUIDField(db_index=True)
    approving_device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="sent_provisions",
    )
    target_device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="received_provisions",
    )
    ephemeral_public_key_b64 = models.TextField()
    nonce_b64 = models.CharField(max_length=64, blank=True, default="")
    ciphertext_b64 = models.TextField()
    signature_b64 = models.TextField(blank=True, default="")
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "e2ee_device_provisions"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(approving_device=F("target_device")),
                name="chk_e2ee_prov_distinct_devices",
            ),
        ]


class E2eeEncryptedBackup(models.Model):
    """Zero-knowledge client-encrypted backup blob (server never knows passphrase/key)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auth_user_id = models.UUIDField(unique=True)
    wrapping_alg = models.CharField(max_length=48, default="PBKDF2-SHA256-AES-256-GCM")
    kdf_salt_b64 = models.CharField(max_length=128)
    kdf_iterations = models.PositiveIntegerField(default=600_000)
    nonce_b64 = models.CharField(max_length=64)
    ciphertext_b64 = models.TextField()
    backup_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "e2ee_encrypted_backups"
        constraints = [
            models.CheckConstraint(
                condition=Q(kdf_iterations__gte=600_000),
                name="chk_e2ee_backup_kdf_iters_600k",
            ),
            models.CheckConstraint(
                condition=Q(backup_version__in=[1, 2]),
                name="chk_e2ee_backup_version_v1_v2",
            ),
        ]


class AudioCallE2eeKeyEnvelope(models.Model):
    """Client-encrypted LiveKit SFrame media key envelopes shared per active participant device."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    call = models.ForeignKey(
        "calls.AudioCall",
        on_delete=models.CASCADE,
        related_name="e2ee_key_envelopes",
    )
    sender_auth_user_id = models.UUIDField(db_index=True)
    sender_device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="sent_call_key_envelopes",
    )
    recipient_auth_user_id = models.UUIDField(db_index=True)
    recipient_device = models.ForeignKey(
        "devices.UserDevice",
        on_delete=models.CASCADE,
        related_name="received_call_key_envelopes",
    )
    key_epoch = models.PositiveIntegerField(default=1)
    mls_epoch = models.BigIntegerField(default=0)
    ciphertext_b64 = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "audio_call_e2ee_keys"
        ordering = ["key_epoch", "created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(key_epoch__gte=1), name="chk_call_e2ee_epoch_pos"),
            models.UniqueConstraint(
                fields=["call", "recipient_device", "key_epoch"],
                name="uq_call_e2ee_recipient_epoch",
            ),
        ]
