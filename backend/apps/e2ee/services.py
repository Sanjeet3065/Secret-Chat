"""E2EE services: device identity, KeyPackage claim, MLS commits, verification & SFrame keys."""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.services import ensure_user_records, record_audit_event, sanitize_event_reference
from apps.calls.models import AudioCall, AudioCallParticipant
from apps.common.db_context import rls_elevated_scope
from apps.contacts.services import get_blocked_peer_ids, is_blocked_pair
from apps.devices.models import UserDevice
from apps.e2ee.crypto_utils import (
    SUPPORTED_CIPHERSUITES,
    compute_account_fingerprint_sha256,
    compute_device_fingerprint_sha256,
    compute_pair_safety_numbers,
    decode_strict_b64,
    verify_device_endorsement_signature,
    verify_device_proof_of_possession,
    verify_provision_envelope_signature,
)
from apps.e2ee.models import (
    AudioCallE2eeKeyEnvelope,
    E2eeDeviceKey,
    E2eeDeviceProvisionEnvelope,
    E2eeEncryptedBackup,
    E2eeKeyPackage,
    E2eeMlsCommit,
    E2eeMlsWelcome,
    E2eePeerVerification,
)
from apps.groups.models import GroupConversation, GroupParticipant
from apps.messaging.models import DirectConversation
from apps.profiles.models import UserProfile

logger = logging.getLogger(__name__)

KEY_PACKAGE_EXPIRY_DAYS = 30
KEY_PACKAGE_RESERVATION_SECONDS = 90
MAX_KEY_PACKAGES_PER_UPLOAD = 100
PROVISION_ENVELOPE_TTL_MINUTES = 15
BACKUP_SUPPORTED_VERSIONS = {1, 2}


class E2eeConflictError(Exception):
    """Raised when MLS commit epoch or key-package state conflicts with concurrent update."""

    def __init__(self, code: str, message: str, *, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload or {}


def _require_active_user(auth_user_id: uuid.UUID) -> UserProfile:
    prof = UserProfile.objects.filter(auth_user_id=auth_user_id, account_status="active").first()
    if prof is None:
        raise PermissionDenied("Active account profile required for E2EE operations.")
    return prof


def require_active_e2ee_device(
    *,
    auth_user_id: uuid.UUID,
    device_id: uuid.UUID,
) -> tuple[UserDevice, E2eeDeviceKey]:
    """Verify device ownership, non-revoked UserDevice, and ACTIVE E2eeDeviceKey trust state."""
    dev = UserDevice.objects.filter(
        id=device_id,
        auth_user_id=auth_user_id,
        revoked_at__isnull=True,
    ).first()
    if dev is None:
        raise PermissionDenied("Active non-revoked device is required.")
    key = E2eeDeviceKey.objects.filter(
        device=dev,
        auth_user_id=auth_user_id,
        trust_state=E2eeDeviceKey.TrustState.ACTIVE,
        revoked_at__isnull=True,
    ).first()
    if key is None:
        raise PermissionDenied("Device E2EE identity is pending approval or revoked.")
    return dev, key


def _available_key_packages_qs(device: UserDevice, now: Any):
    """Return unconsumed, unexpired KeyPackages whose soft reservation (if any) has expired."""
    stale_cutoff = now - timedelta(seconds=KEY_PACKAGE_RESERVATION_SECONDS)
    return E2eeKeyPackage.objects.filter(
        Q(device=device),
        Q(consumed_at__isnull=True),
        Q(expires_at__gt=now),
        Q(reserved_at__isnull=True) | Q(reserved_at__lt=stale_cutoff),
    )


def _claim_one_key_package_for_device(
    *,
    device: UserDevice,
    claimant_auth_user_id: uuid.UUID,
    now: Any,
) -> E2eeKeyPackage | None:
    """
    Reserve one unused KeyPackage with a bounded 90s TTL (F-07/F-12) so concurrent
    claimants never collide while a crashed client cannot permanently exhaust KeyPackages.
    Final consumption (`consumed_at`) is stamped when `commit_mls_epoch()` succeeds.
    """
    qs = _available_key_packages_qs(device, now).order_by("is_last_resort", "created_at")
    if getattr(connection.features, "has_select_for_update_skip_locked", False):
        qs = qs.select_for_update(skip_locked=True)
    else:
        qs = qs.select_for_update()

    kp = qs.first()
    if kp is None:
        return None
    if not kp.is_last_resort:
        kp.reserved_at = now
        kp.reserved_by_auth_user_id = claimant_auth_user_id
        kp.save(update_fields=["reserved_at", "reserved_by_auth_user_id"])
    return kp


def purge_call_e2ee_key_envelopes(
    *,
    call_id: uuid.UUID,
    target_auth_user_id: uuid.UUID | None = None,
) -> int:
    """
    Authoritative DB-state-enforced cleanup for `audio_call_e2ee_keys` (F-01).
    Uses SECURITY DEFINER `public.purge_inactive_call_e2ee_keys()` on PostgreSQL so no
    freely settable custom GUC (`app.allow_call_cleanup`) is trusted as an auth boundary.
    """
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.purge_inactive_call_e2ee_keys(%s, %s);",
                [call_id, target_auth_user_id],
            )
            row = cursor.fetchone()
            return int(row[0]) if row and row[0] is not None else 0

    call_row = AudioCall.objects.filter(id=call_id).first()
    if call_row is None:
        return 0
    is_terminal = call_row.status in AudioCall.TERMINAL_STATUSES
    if target_auth_user_id is None:
        if not is_terminal:
            return 0
        deleted_count, _ = AudioCallE2eeKeyEnvelope.objects.filter(call_id=call_id).delete()
        return int(deleted_count)

    still_active = AudioCallParticipant.objects.filter(
        call_id=call_id,
        auth_user_id=target_auth_user_id,
        is_active=True,
    ).exists()
    if not is_terminal and still_active:
        return 0
    deleted_count, _ = (
        AudioCallE2eeKeyEnvelope.objects.filter(call_id=call_id)
        .filter(
            Q(recipient_auth_user_id=target_auth_user_id)
            | Q(sender_auth_user_id=target_auth_user_id)
        )
        .delete()
    )
    return int(deleted_count)


def _store_key_packages_in_tx(
    *,
    device: UserDevice,
    device_key: E2eeDeviceKey,
    auth_user_id: uuid.UUID,
    ciphersuite: str,
    raw_packages: list[str],
    mark_last_resort: bool = False,
    now: Any,
) -> int:
    if len(raw_packages) > MAX_KEY_PACKAGES_PER_UPLOAD:
        raise ValidationError(
            f"Cannot upload more than {MAX_KEY_PACKAGES_PER_UPLOAD} KeyPackages per batch."
        )
    added = 0
    expires = now + timedelta(days=KEY_PACKAGE_EXPIRY_DAYS)
    for b64_pkg in raw_packages:
        raw = decode_strict_b64(b64_pkg, min_len=32, max_len=16384)
        digest = hashlib.sha256(raw).hexdigest()
        if E2eeKeyPackage.objects.filter(package_hash_sha256=digest).exists():
            continue
        E2eeKeyPackage.objects.create(
            device_key=device_key,
            device=device,
            auth_user_id=auth_user_id,
            ciphersuite=ciphersuite,
            package_hash_sha256=digest,
            key_package_b64=b64_pkg,
            is_last_resort=mark_last_resort and added == len(raw_packages) - 1,
            expires_at=expires,
        )
        added += 1
    return added


def register_e2ee_device(
    *,
    auth_user_id: uuid.UUID,
    device_id: uuid.UUID | None,
    device_label: str,
    platform: str,
    ciphersuite: str,
    identity_public_key_b64: str,
    signing_public_key_b64: str,
    proof_signature_b64: str,
    key_packages: list[str],
) -> dict[str, Any]:
    """
    Register or sync an E2EE device cryptographic identity.
    First active device becomes `active`; subsequent newly enrolled devices start as
    `pending_approval` until approved by an existing active device.
    """
    if ciphersuite not in SUPPORTED_CIPHERSUITES:
        raise ValidationError("Unsupported E2EE ciphersuite.")

    safe_label = sanitize_event_reference(device_label)[:64] or "Web Browser"
    safe_platform = platform if platform in ("web", "ios", "android") else "web"
    now = timezone.now()

    ws_events: list[dict[str, Any]] = []
    rotated_dc_ids: list[uuid.UUID] = []
    rotated_grp_ids: list[uuid.UUID] = []
    with transaction.atomic():
        locked_profile = (
            UserProfile.objects.select_for_update()
            .filter(auth_user_id=auth_user_id)
            .first()
        )
        if locked_profile is None:
            ensure_user_records(auth_user_id=auth_user_id)
            locked_profile = (
                UserProfile.objects.select_for_update()
                .filter(auth_user_id=auth_user_id)
                .first()
            )
        if (
            locked_profile is None
            or locked_profile.account_status != UserProfile.AccountStatus.ACTIVE
        ):
            raise PermissionDenied("Active account is required for E2EE operations.")

        if device_id is not None:
            dev = (
                UserDevice.objects.select_for_update()
                .filter(id=device_id, auth_user_id=auth_user_id)
                .first()
            )
            if dev is None:
                if UserDevice.objects.filter(id=device_id).exists():
                    raise PermissionDenied("Target device identifier is unavailable.")
                if UserDevice.objects.filter(
                    auth_user_id=auth_user_id,
                    device_label=safe_label,
                    platform=safe_platform,
                ).exists():
                    safe_label = f"{safe_label[:54]}-{str(device_id)[:8]}"
                dev = UserDevice.objects.create(
                    id=device_id,
                    auth_user_id=auth_user_id,
                    device_label=safe_label,
                    platform=safe_platform,
                    last_active_at=now,
                )
            elif dev.revoked_at is not None:
                raise PermissionDenied("Revoked devices cannot be re-enrolled.")
        else:
            dev = (
                UserDevice.objects.select_for_update()
                .filter(
                    auth_user_id=auth_user_id,
                    device_label=safe_label,
                    platform=safe_platform,
                )
                .first()
            )
            if dev is not None and dev.revoked_at is not None:
                raise PermissionDenied(
                    "Existing device label is revoked; choose a fresh device label to enroll."
                )
            if dev is None:
                dev = UserDevice.objects.create(
                    auth_user_id=auth_user_id,
                    device_label=safe_label,
                    platform=safe_platform,
                    last_active_at=now,
                )

        existing_key = (
            E2eeDeviceKey.objects.select_for_update().filter(device=dev).first()
        )
        target_version = existing_key.key_version if existing_key is not None else 1
        same_keys = (
            existing_key is not None
            and existing_key.ciphersuite == ciphersuite
            and existing_key.signing_public_key_b64 == signing_public_key_b64
            and existing_key.identity_public_key_b64 == identity_public_key_b64
        )
        if existing_key is not None and not same_keys:
            target_version = existing_key.key_version + 1

        try:
            signing_raw, identity_raw = verify_device_proof_of_possession(
                auth_user_id=auth_user_id,
                device_id=dev.id,
                ciphersuite=ciphersuite,
                signing_public_key_b64=signing_public_key_b64,
                identity_public_key_b64=identity_public_key_b64,
                proof_signature_b64=proof_signature_b64,
                key_version=target_version,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        fp = compute_device_fingerprint_sha256(signing_raw, identity_raw)
        has_other_active = (
            E2eeDeviceKey.objects.filter(
                auth_user_id=auth_user_id,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
            )
            .exclude(device=dev)
            .exists()
        )

        if existing_key is not None:
            if existing_key.trust_state == E2eeDeviceKey.TrustState.REVOKED:
                raise PermissionDenied("Revoked E2EE device key cannot be reactivated.")
            if not same_keys:
                E2eeKeyPackage.objects.filter(device=dev, consumed_at__isnull=True).delete()
                existing_key.ciphersuite = ciphersuite
                existing_key.identity_public_key_b64 = identity_public_key_b64
                existing_key.signing_public_key_b64 = signing_public_key_b64
                existing_key.proof_signature_b64 = proof_signature_b64
                existing_key.identity_fingerprint_sha256 = fp
                existing_key.key_version = target_version
                existing_key.rotated_at = now
                if has_other_active:
                    existing_key.trust_state = E2eeDeviceKey.TrustState.PENDING_APPROVAL
                    existing_key.approved_by_device = None
                    existing_key.endorsed_by_device = None
                    existing_key.endorsement_signature_b64 = ""
                    existing_key.approved_at = None
                    ws_events.append(
                        {
                            "target_auth_user_id": str(auth_user_id),
                            "payload": {
                                "type": "e2ee.device.pending_approval",
                                "device_id": str(dev.id),
                                "device_label": dev.device_label,
                                "platform": dev.platform,
                                "fingerprint": fp[:24],
                            },
                        }
                    )
                else:
                    existing_key.approved_by_device = None
                    existing_key.endorsed_by_device = None
                    existing_key.endorsement_signature_b64 = ""
                    existing_key.approved_at = now
                existing_key.save()
                rotated_dc_ids, rotated_grp_ids = _mark_user_conversations_rekey_required(
                    auth_user_id
                )
                record_audit_event(
                    actor_auth_user_id=auth_user_id,
                    event_type="e2ee_device_key_rotated",
                    event_reference=f"dev:{str(dev.id)[:8]}:v{target_version}",
                )
            key_obj = existing_key
        else:
            initial_state = (
                E2eeDeviceKey.TrustState.PENDING_APPROVAL
                if has_other_active
                else E2eeDeviceKey.TrustState.ACTIVE
            )
            key_obj = E2eeDeviceKey.objects.create(
                device=dev,
                auth_user_id=auth_user_id,
                ciphersuite=ciphersuite,
                identity_public_key_b64=identity_public_key_b64,
                signing_public_key_b64=signing_public_key_b64,
                proof_signature_b64=proof_signature_b64,
                identity_fingerprint_sha256=fp,
                key_version=target_version,
                trust_state=initial_state,
                approved_at=now if initial_state == E2eeDeviceKey.TrustState.ACTIVE else None,
            )
            if initial_state == E2eeDeviceKey.TrustState.PENDING_APPROVAL:
                ws_events.append(
                    {
                        "target_auth_user_id": str(auth_user_id),
                        "payload": {
                            "type": "e2ee.device.pending_approval",
                            "device_id": str(dev.id),
                            "device_label": dev.device_label,
                            "platform": dev.platform,
                            "fingerprint": fp[:24],
                        },
                    }
                )

        if key_packages:
            _store_key_packages_in_tx(
                device=dev,
                device_key=key_obj,
                auth_user_id=auth_user_id,
                ciphersuite=ciphersuite,
                raw_packages=key_packages,
                now=now,
            )

        dev.last_active_at = now
        dev.save(update_fields=["last_active_at"])

        available_kps = _available_key_packages_qs(dev, now).count()

        record_audit_event(
            actor_auth_user_id=auth_user_id,
            event_type="e2ee_device_registered",
            event_reference=f"dev:{str(dev.id)[:8]}:{key_obj.trust_state}",
        )

    for cid in rotated_dc_ids:
        ws_events.append(
            {
                "conversation_id": str(cid),
                "payload": {
                    "type": "e2ee.rekey_required",
                    "conversation_id": str(cid),
                    "reason": "device_key_rotated",
                },
            }
        )
    for gid in rotated_grp_ids:
        ws_events.append(
            {
                "group_id": str(gid),
                "payload": {
                    "type": "e2ee.rekey_required",
                    "group_id": str(gid),
                    "reason": "device_key_rotated",
                },
            }
        )

    return {
        "device_id": str(dev.id),
        "device_label": dev.device_label,
        "platform": dev.platform,
        "ciphersuite": key_obj.ciphersuite,
        "trust_state": key_obj.trust_state,
        "key_version": key_obj.key_version,
        "identity_fingerprint_sha256": key_obj.identity_fingerprint_sha256,
        "available_key_packages": available_kps,
        "needs_approval_from_existing_device": (
            key_obj.trust_state == E2eeDeviceKey.TrustState.PENDING_APPROVAL
        ),
        "ws_events": ws_events,
    }


def upload_device_key_packages(
    *,
    auth_user_id: uuid.UUID,
    device_id: uuid.UUID,
    key_packages: list[str],
) -> dict[str, Any]:
    _require_active_user(auth_user_id)
    now = timezone.now()
    with transaction.atomic():
        dev = (
            UserDevice.objects.select_for_update()
            .filter(id=device_id, auth_user_id=auth_user_id, revoked_at__isnull=True)
            .first()
        )
        if dev is None:
            raise PermissionDenied("Active non-revoked device is required.")
        key_obj = E2eeDeviceKey.objects.filter(
            device=dev,
            auth_user_id=auth_user_id,
        ).exclude(trust_state=E2eeDeviceKey.TrustState.REVOKED).first()
        if key_obj is None:
            raise PermissionDenied("Device does not hold an active or pending E2EE key.")

        added = _store_key_packages_in_tx(
            device=dev,
            device_key=key_obj,
            auth_user_id=auth_user_id,
            ciphersuite=key_obj.ciphersuite,
            raw_packages=key_packages,
            now=now,
        )
        available = _available_key_packages_qs(dev, now).count()
    return {
        "device_id": str(dev.id),
        "added_count": added,
        "available_key_packages": available,
    }


def _mark_user_conversations_rekey_required(
    auth_user_id: uuid.UUID,
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    dc_ids = list(
        DirectConversation.objects.filter(
            Q(participant_low_auth_id=auth_user_id) | Q(participant_high_auth_id=auth_user_id),
            status=DirectConversation.Status.ACTIVE,
            e2ee_enabled=True,
        ).values_list("id", flat=True)
    )
    if dc_ids:
        DirectConversation.objects.filter(id__in=dc_ids).update(mls_rekey_required=True)

    grp_ids = list(
        GroupParticipant.objects.filter(
            user_auth_user_id=auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
            group__e2ee_enabled=True,
        ).values_list("group_id", flat=True)
    )
    if grp_ids:
        GroupConversation.objects.filter(id__in=grp_ids).update(mls_rekey_required=True)

    return dc_ids, grp_ids


def approve_pending_device(
    *,
    auth_user_id: uuid.UUID,
    approving_device_id: uuid.UUID,
    target_device_id: uuid.UUID,
    endorsement_signature_b64: str = "",
    provision_envelope: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Approve a newly registered device exclusively from an existing ACTIVE device."""
    _require_active_user(auth_user_id)
    if approving_device_id == target_device_id:
        raise PermissionDenied("A pending device cannot self-approve.")

    now = timezone.now()
    with transaction.atomic():
        approving_dev, approving_key = require_active_e2ee_device(
            auth_user_id=auth_user_id,
            device_id=approving_device_id,
        )
        target_dev = (
            UserDevice.objects.select_for_update()
            .filter(id=target_device_id, auth_user_id=auth_user_id, revoked_at__isnull=True)
            .first()
        )
        if target_dev is None:
            raise PermissionDenied("Target device not found or already revoked.")

        target_key = E2eeDeviceKey.objects.select_for_update().filter(device=target_dev).first()
        if target_key is None:
            raise ValidationError("Target device has no E2EE key uploaded.")
        if target_key.trust_state == E2eeDeviceKey.TrustState.REVOKED:
            raise PermissionDenied("Revoked device cannot be approved.")

        clean_endorsement = (endorsement_signature_b64 or "").strip()
        if clean_endorsement:
            try:
                verify_device_endorsement_signature(
                    ciphersuite=approving_key.ciphersuite,
                    approving_signing_public_key_b64=approving_key.signing_public_key_b64,
                    auth_user_id=auth_user_id,
                    approving_device_id=approving_dev.id,
                    target_device_id=target_dev.id,
                    target_ciphersuite=target_key.ciphersuite,
                    target_signing_public_key_b64=target_key.signing_public_key_b64,
                    target_identity_public_key_b64=target_key.identity_public_key_b64,
                    target_key_version=target_key.key_version,
                    endorsement_signature_b64=clean_endorsement,
                )
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

        target_key.trust_state = E2eeDeviceKey.TrustState.ACTIVE
        target_key.approved_by_device = approving_dev
        target_key.approved_at = now
        if clean_endorsement:
            target_key.endorsed_by_device = approving_dev
            target_key.endorsement_signature_b64 = clean_endorsement
        target_key.save(
            update_fields=[
                "trust_state",
                "approved_by_device",
                "endorsed_by_device",
                "endorsement_signature_b64",
                "approved_at",
                "updated_at",
            ]
        )

        if provision_envelope:
            decode_strict_b64(
                provision_envelope["ephemeral_public_key_b64"], min_len=32, max_len=256
            )
            prov_nonce = (provision_envelope.get("nonce_b64") or "").strip()
            if prov_nonce:
                decode_strict_b64(prov_nonce, min_len=12, max_len=32)
            decode_strict_b64(provision_envelope["ciphertext_b64"], min_len=16, max_len=131072)
            prov_sig = (provision_envelope.get("signature_b64") or "").strip()
            if prov_sig:
                try:
                    verify_provision_envelope_signature(
                        ciphersuite=approving_key.ciphersuite,
                        approving_signing_public_key_b64=approving_key.signing_public_key_b64,
                        auth_user_id=auth_user_id,
                        approving_device_id=approving_dev.id,
                        target_device_id=target_dev.id,
                        ephemeral_public_key_b64=provision_envelope["ephemeral_public_key_b64"],
                        ciphertext_b64=provision_envelope["ciphertext_b64"],
                        nonce_b64=prov_nonce,
                        signature_b64=prov_sig,
                    )
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc
            E2eeDeviceProvisionEnvelope.objects.create(
                owner_auth_user_id=auth_user_id,
                approving_device=approving_dev,
                target_device=target_dev,
                ephemeral_public_key_b64=provision_envelope["ephemeral_public_key_b64"],
                nonce_b64=prov_nonce,
                ciphertext_b64=provision_envelope["ciphertext_b64"],
                signature_b64=prov_sig,
                expires_at=now + timedelta(minutes=PROVISION_ENVELOPE_TTL_MINUTES),
            )

        dc_ids, grp_ids = _mark_user_conversations_rekey_required(auth_user_id)
        record_audit_event(
            actor_auth_user_id=auth_user_id,
            event_type="e2ee_device_approved",
            event_reference=f"dev:{str(target_dev.id)[:8]}",
        )

    ws_events: list[dict[str, Any]] = [
        {
            "target_auth_user_id": str(auth_user_id),
            "payload": {
                "type": "e2ee.device.approved",
                "device_id": str(target_dev.id),
                "approved_by_device_id": str(approving_dev.id),
            },
        }
    ]
    for cid in dc_ids:
        ws_events.append(
            {
                "conversation_id": str(cid),
                "payload": {
                    "type": "e2ee.rekey_required",
                    "conversation_id": str(cid),
                    "reason": "device_approved",
                },
            }
        )
    for gid in grp_ids:
        ws_events.append(
            {
                "group_id": str(gid),
                "payload": {
                    "type": "e2ee.rekey_required",
                    "group_id": str(gid),
                    "reason": "device_approved",
                },
            }
        )

    return {
        "device_id": str(target_dev.id),
        "trust_state": target_key.trust_state,
        "approved_by_device_id": str(approving_dev.id),
        "ws_events": ws_events,
    }


def revoke_e2ee_device(
    *,
    auth_user_id: uuid.UUID,
    target_device_id: uuid.UUID,
) -> dict[str, Any]:
    """Revoke user device permanently, wipe unused KeyPackages & trigger rekeys."""
    _require_active_user(auth_user_id)
    now = timezone.now()
    with transaction.atomic():
        dev = (
            UserDevice.objects.select_for_update()
            .filter(id=target_device_id, auth_user_id=auth_user_id)
            .first()
        )
        if dev is None:
            raise PermissionDenied("Device not found for this account.")
        if dev.revoked_at is None:
            dev.revoked_at = now
            dev.save(update_fields=["revoked_at"])

        key_obj = E2eeDeviceKey.objects.select_for_update().filter(device=dev).first()
        if key_obj is not None and key_obj.trust_state != E2eeDeviceKey.TrustState.REVOKED:
            key_obj.trust_state = E2eeDeviceKey.TrustState.REVOKED
            key_obj.revoked_at = now
            key_obj.save(update_fields=["trust_state", "revoked_at", "updated_at"])

        E2eeKeyPackage.objects.filter(device=dev, consumed_at__isnull=True).delete()
        E2eeDeviceProvisionEnvelope.objects.filter(
            Q(approving_device=dev) | Q(target_device=dev),
            consumed_at__isnull=True,
        ).delete()
        AudioCallE2eeKeyEnvelope.objects.filter(
            Q(sender_device=dev) | Q(recipient_device=dev)
        ).delete()

        active_call_ids = list(
            AudioCallParticipant.objects.filter(
                auth_user_id=auth_user_id,
                is_active=True,
                call__status__in=AudioCall.ACTIVE_STATUSES,
                call__encryption_mode=AudioCall.EncryptionMode.SFRAME_E2EE_V1,
            ).values_list("call_id", flat=True)
        )
        call_notify_targets: list[tuple[uuid.UUID, uuid.UUID]] = []
        if active_call_ids:
            call_notify_targets = list(
                AudioCallParticipant.objects.filter(
                    call_id__in=active_call_ids,
                    is_active=True,
                ).values_list("call_id", "auth_user_id")
            )

        dc_ids, grp_ids = _mark_user_conversations_rekey_required(auth_user_id)
        record_audit_event(
            actor_auth_user_id=auth_user_id,
            event_type="e2ee_device_revoked",
            event_reference=f"dev:{str(dev.id)[:8]}",
        )

    ws_events: list[dict[str, Any]] = [
        {
            "target_auth_user_id": str(auth_user_id),
            "payload": {
                "type": "e2ee.device.revoked",
                "device_id": str(dev.id),
                "revoked_at": dev.revoked_at.isoformat() if dev.revoked_at else now.isoformat(),
            },
        }
    ]
    for cid, uid in call_notify_targets:
        ws_events.append(
            {
                "target_auth_user_id": str(uid),
                "payload": {
                    "type": "call.e2ee_rotate_required",
                    "call_id": str(cid),
                    "reason": "device_revoked",
                },
            }
        )
    for cid in dc_ids:
        ws_events.append(
            {
                "conversation_id": str(cid),
                "payload": {
                    "type": "e2ee.rekey_required",
                    "conversation_id": str(cid),
                    "reason": "device_revoked",
                },
            }
        )
    for gid in grp_ids:
        ws_events.append(
            {
                "group_id": str(gid),
                "payload": {
                    "type": "e2ee.rekey_required",
                    "group_id": str(gid),
                    "reason": "device_revoked",
                },
            }
        )

    return {
        "device_id": str(dev.id),
        "revoked": True,
        "revoked_at": dev.revoked_at.isoformat() if dev.revoked_at else now.isoformat(),
        "ws_events": ws_events,
    }


def _evaluate_peer_verification(
    *,
    owner_auth_user_id: uuid.UUID,
    peer_auth_user_id: uuid.UUID,
    peer_active_keys: list[E2eeDeviceKey],
    self_active_keys: list[E2eeDeviceKey],
) -> dict[str, Any]:
    peer_fp = compute_account_fingerprint_sha256(
        [k.identity_fingerprint_sha256 for k in peer_active_keys]
    )
    self_fp = compute_account_fingerprint_sha256(
        [k.identity_fingerprint_sha256 for k in self_active_keys]
    )

    if not peer_active_keys:
        return {
            "verification_state": "unverified",
            "identity_changed": False,
            "peer_fingerprint": "",
            "self_fingerprint": self_fp if self_active_keys else "",
            "safety_number_60": "",
            "qr_payload": "",
            "verified_at": None,
        }

    pin = E2eePeerVerification.objects.filter(
        owner_auth_user_id=owner_auth_user_id,
        peer_auth_user_id=peer_auth_user_id,
    ).first()
    if pin is None:
        pin = E2eePeerVerification.objects.create(
            owner_auth_user_id=owner_auth_user_id,
            peer_auth_user_id=peer_auth_user_id,
            pinned_identity_fingerprint_sha256=peer_fp,
            verification_state=E2eePeerVerification.VerificationState.UNVERIFIED,
        )
    elif pin.pinned_identity_fingerprint_sha256 != peer_fp:
        # Never silently trust changed peer device keys!
        pin.verification_state = E2eePeerVerification.VerificationState.IDENTITY_CHANGED
        pin.verified_at = None
        pin.save(update_fields=["verification_state", "verified_at", "updated_at"])

    safety = compute_pair_safety_numbers(
        owner_auth_user_id,
        self_fp if self_active_keys else "",
        peer_auth_user_id,
        peer_fp,
    )
    return {
        "verification_state": pin.verification_state,
        "identity_changed": (
            pin.verification_state == E2eePeerVerification.VerificationState.IDENTITY_CHANGED
        ),
        "peer_fingerprint": peer_fp,
        "self_fingerprint": self_fp if self_active_keys else "",
        "safety_number_60": safety["safety_number_60"],
        "qr_payload": safety["qr_payload"],
        "verified_at": pin.verified_at.isoformat() if pin.verified_at else None,
    }


def _build_group_member_tag(group_id: uuid.UUID, auth_user_id: uuid.UUID) -> str:
    secret = (getattr(settings, "SECRET_KEY", "") or "pmp-e2ee-member-tag").encode("utf-8")
    msg = f"pmp-grp-member-v1:{group_id}:{auth_user_id}".encode("ascii")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:16]


def get_direct_conversation_e2ee_state(
    *,
    conversation_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    claim_packages: bool = False,
    target_device_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    _require_active_user(actor_auth_user_id)
    now = timezone.now()
    claim_filter_set = set(target_device_ids) if target_device_ids else None
    with rls_elevated_scope("app.allow_e2ee_lookup"), transaction.atomic():
        conv = DirectConversation.objects.select_for_update().filter(id=conversation_id).first()
        if conv is None:
            raise PermissionDenied("Conversation not found.")
        if actor_auth_user_id not in (
            conv.participant_low_auth_id,
            conv.participant_high_auth_id,
        ):
            raise PermissionDenied("Conversation not accessible.")
        peer_uid = (
            conv.participant_high_auth_id
            if conv.participant_low_auth_id == actor_auth_user_id
            else conv.participant_low_auth_id
        )
        if is_blocked_pair(actor_auth_user_id, peer_uid):
            raise PermissionDenied("Conversation is unavailable due to safety restrictions.")

        self_keys = list(
            E2eeDeviceKey.objects.select_related("device")
            .filter(
                auth_user_id=actor_auth_user_id,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
                device__revoked_at__isnull=True,
            )
            .order_by("device_id")
        )
        peer_keys = list(
            E2eeDeviceKey.objects.select_related("device")
            .filter(
                auth_user_id=peer_uid,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
                device__revoked_at__isnull=True,
            )
            .order_by("device_id")
        )

        verif = _evaluate_peer_verification(
            owner_auth_user_id=actor_auth_user_id,
            peer_auth_user_id=peer_uid,
            peer_active_keys=peer_keys,
            self_active_keys=self_keys,
        )

        bundles: list[dict[str, Any]] = []
        for owner_role, keys in (("self", self_keys), ("peer", peer_keys)):
            for k in keys:
                entry: dict[str, Any] = {
                    "device_id": str(k.device_id),
                    "owner_role": owner_role,
                    "device_label": (
                        k.device.device_label if owner_role == "self" else "Authorized Device"
                    ),
                    "platform": k.device.platform,
                    "ciphersuite": k.ciphersuite,
                    "signing_public_key_b64": k.signing_public_key_b64,
                    "identity_public_key_b64": k.identity_public_key_b64,
                    "identity_fingerprint_sha256": k.identity_fingerprint_sha256,
                    "key_version": k.key_version,
                    "proof_signature_b64": k.proof_signature_b64,
                    "endorsed_by_device_id": (
                        str(k.endorsed_by_device_id) if k.endorsed_by_device_id else None
                    ),
                    "endorsement_signature_b64": k.endorsement_signature_b64 or "",
                }
                should_claim = claim_packages and (
                    claim_filter_set is None or k.device_id in claim_filter_set
                )
                if should_claim:
                    kp = _claim_one_key_package_for_device(
                        device=k.device,
                        claimant_auth_user_id=actor_auth_user_id,
                        now=now,
                    )
                    if kp is None:
                        raise E2eeConflictError(
                            "key_package_exhausted",
                            "Peer or own device has no available one-time KeyPackages.",
                        )
                    entry["key_package_b64"] = kp.key_package_b64
                    entry["key_package_hash"] = kp.package_hash_sha256
                bundles.append(entry)

    if not self_keys or not peer_keys:
        enc_status = "setup_incomplete"
    elif verif["identity_changed"]:
        enc_status = "identity_changed"
    elif conv.mls_rekey_required:
        enc_status = "rekey_required"
    elif conv.e2ee_enabled and conv.current_mls_epoch >= 1:
        enc_status = (
            "encrypted"
            if verif["verification_state"] == E2eePeerVerification.VerificationState.VERIFIED
            else "encrypted_unverified"
        )
    else:
        enc_status = "setup_incomplete"

    return {
        "conversation_id": str(conv.id),
        "e2ee_enabled": bool(conv.e2ee_enabled),
        "current_mls_epoch": conv.current_mls_epoch,
        "mls_rekey_required": bool(conv.mls_rekey_required),
        "encryption_status": enc_status,
        "verification": verif,
        "devices": bundles,
    }


def verify_direct_conversation_peer(
    *,
    conversation_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    expected_fingerprint: str | None = None,
    expected_safety_number_60: str | None = None,
) -> dict[str, Any]:
    """Explicitly mark a contact's current public device keys as verified by the owner."""
    _require_active_user(actor_auth_user_id)
    now = timezone.now()
    with rls_elevated_scope("app.allow_e2ee_lookup"), transaction.atomic():
        conv = DirectConversation.objects.filter(id=conversation_id).first()
        if conv is None or actor_auth_user_id not in (
            conv.participant_low_auth_id,
            conv.participant_high_auth_id,
        ):
            raise PermissionDenied("Conversation not found.")
        peer_uid = (
            conv.participant_high_auth_id
            if conv.participant_low_auth_id == actor_auth_user_id
            else conv.participant_low_auth_id
        )
        if is_blocked_pair(actor_auth_user_id, peer_uid):
            raise PermissionDenied("Conversation is unavailable.")

        self_keys = list(
            E2eeDeviceKey.objects.filter(
                auth_user_id=actor_auth_user_id,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
                device__revoked_at__isnull=True,
            )
        )
        peer_keys = list(
            E2eeDeviceKey.objects.filter(
                auth_user_id=peer_uid,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
                device__revoked_at__isnull=True,
            )
        )
        if not peer_keys or not self_keys:
            raise ValidationError("Both users must have active E2EE devices before verifying.")

        peer_fp = compute_account_fingerprint_sha256(
            [k.identity_fingerprint_sha256 for k in peer_keys]
        )
        self_fp = compute_account_fingerprint_sha256(
            [k.identity_fingerprint_sha256 for k in self_keys]
        )
        safety = compute_pair_safety_numbers(actor_auth_user_id, self_fp, peer_uid, peer_fp)

        if expected_fingerprint:
            if not hmac.compare_digest(expected_fingerprint.strip().lower(), peer_fp.lower()):
                raise E2eeConflictError(
                    "identity_fingerprint_mismatch",
                    "Contact security key changed during verification; re-check safety code.",
                )
        if expected_safety_number_60:
            normalized_input = "".join(expected_safety_number_60.split())
            expected_compact = "".join(safety["safety_number_60"].split())
            if not hmac.compare_digest(normalized_input, expected_compact):
                raise E2eeConflictError(
                    "safety_number_mismatch",
                    "Provided safety verification number does not match current peer device keys.",
                )

        E2eePeerVerification.objects.update_or_create(
            owner_auth_user_id=actor_auth_user_id,
            peer_auth_user_id=peer_uid,
            defaults={
                "pinned_identity_fingerprint_sha256": peer_fp,
                "verification_state": E2eePeerVerification.VerificationState.VERIFIED,
                "verified_at": now,
            },
        )
        record_audit_event(
            actor_auth_user_id=actor_auth_user_id,
            event_type="e2ee_peer_verified",
            event_reference=f"conv:{str(conv.id)[:8]}",
        )

    return {
        "verified": True,
        "verification_state": E2eePeerVerification.VerificationState.VERIFIED,
        "peer_fingerprint": peer_fp,
        "safety_number_60": safety["safety_number_60"],
        "verified_at": now.isoformat(),
    }


def get_group_e2ee_state(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    claim_packages: bool = False,
    target_device_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """
    Return group E2EE state & opaque per-device key bundles WITHOUT weakening
    ordinary display-name-only roster privacy (never exposes auth_user_id, phones, or roles).
    """
    _require_active_user(actor_auth_user_id)
    now = timezone.now()
    claim_filter_set = set(target_device_ids) if target_device_ids else None
    with rls_elevated_scope("app.allow_e2ee_lookup"), transaction.atomic():
        group = GroupConversation.objects.filter(id=group_id, is_deleted=False).first()
        if group is None:
            raise PermissionDenied("Group not found.")
        actor_gp = GroupParticipant.objects.filter(
            group=group,
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).first()
        if actor_gp is None:
            raise PermissionDenied("Active group membership is required.")

        members = list(
            GroupParticipant.objects.filter(
                group=group,
                status=GroupParticipant.Status.ACTIVE,
            )
        )
        member_uids = [m.user_auth_user_id for m in members]
        profiles = {
            p.auth_user_id: p.display_name
            for p in UserProfile.objects.filter(auth_user_id__in=member_uids)
        }
        keys_qs = list(
            E2eeDeviceKey.objects.select_related("device")
            .filter(
                auth_user_id__in=member_uids,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
                device__revoked_at__isnull=True,
            )
            .order_by("device_id")
        )

        # Evaluate peer identity changes against caller's pinned verifications (privacy-safe)
        keys_by_uid: dict[uuid.UUID, list[E2eeDeviceKey]] = {}
        for k in keys_qs:
            keys_by_uid.setdefault(k.auth_user_id, []).append(k)

        identity_changed_names: list[str] = []
        missing_e2ee_members: list[str] = []
        existing_pins = {
            pv.peer_auth_user_id: pv
            for pv in E2eePeerVerification.objects.filter(
                owner_auth_user_id=actor_auth_user_id,
                peer_auth_user_id__in=[u for u in member_uids if u != actor_auth_user_id],
            )
        }
        for uid in member_uids:
            name = profiles.get(uid, "Member")
            u_keys = keys_by_uid.get(uid, [])
            if not u_keys:
                missing_e2ee_members.append(name)
                continue
            if uid != actor_auth_user_id:
                fp = compute_account_fingerprint_sha256(
                    [k.identity_fingerprint_sha256 for k in u_keys]
                )
                pin = existing_pins.get(uid)
                if pin is not None and pin.pinned_identity_fingerprint_sha256 != fp:
                    identity_changed_names.append(name)

        device_bundles: list[dict[str, Any]] = []
        for k in keys_qs:
            # Cryptographic membership in MLS includes all active group participants
            # consistently (ignoring pairwise social blocks so ratchet tree & encryption align).
            item: dict[str, Any] = {
                "device_id": str(k.device_id),
                "display_name": profiles.get(k.auth_user_id, "Member"),
                "member_tag": _build_group_member_tag(group.id, k.auth_user_id),
                "is_self_device": k.auth_user_id == actor_auth_user_id,
                "ciphersuite": k.ciphersuite,
                "signing_public_key_b64": k.signing_public_key_b64,
                "identity_public_key_b64": k.identity_public_key_b64,
                "identity_fingerprint_sha256": k.identity_fingerprint_sha256,
                "key_version": k.key_version,
                "proof_signature_b64": k.proof_signature_b64,
                "endorsed_by_device_id": (
                    str(k.endorsed_by_device_id) if k.endorsed_by_device_id else None
                ),
                "endorsement_signature_b64": k.endorsement_signature_b64 or "",
            }
            should_claim = claim_packages and (
                claim_filter_set is None or k.device_id in claim_filter_set
            )
            if should_claim:
                kp = _claim_one_key_package_for_device(
                    device=k.device,
                    claimant_auth_user_id=actor_auth_user_id,
                    now=now,
                )
                if kp is None:
                    raise E2eeConflictError(
                        "key_package_exhausted",
                        "One or more group devices lack unused MLS KeyPackages.",
                    )
                item["key_package_b64"] = kp.key_package_b64
                item["key_package_hash"] = kp.package_hash_sha256
            device_bundles.append(item)

    if missing_e2ee_members:
        enc_status = "setup_incomplete"
    elif identity_changed_names:
        enc_status = "identity_changed"
    elif group.mls_rekey_required:
        enc_status = "rekey_required"
    elif group.e2ee_enabled and group.current_mls_epoch >= 1:
        enc_status = "encrypted"
    else:
        enc_status = "setup_incomplete"

    return {
        "group_id": str(group.id),
        "e2ee_enabled": bool(group.e2ee_enabled),
        "current_key_epoch": group.current_key_epoch,
        "current_mls_epoch": group.current_mls_epoch,
        "mls_rekey_required": bool(group.mls_rekey_required),
        "encryption_status": enc_status,
        "identity_changed_members": sorted(identity_changed_names),
        "devices": device_bundles,
    }


def commit_mls_epoch(
    *,
    auth_user_id: uuid.UUID,
    sender_device_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    expected_epoch: int,
    commit_kind: str,
    commit_b64: str,
    ratchet_tree_b64: str = "",
    welcomes: list[dict[str, str]] | None = None,
    consumed_key_package_hashes: list[str] | None = None,
) -> dict[str, Any]:
    """
    Atomically advance a conversation's or group's MLS cryptographic epoch (DS ordering).
    Prevents split-brain forks, rejects unauthorized/revoked targets, and emits realtime updates.
    """
    _require_active_user(auth_user_id)
    decode_strict_b64(commit_b64, min_len=16, max_len=262144)
    if ratchet_tree_b64:
        decode_strict_b64(ratchet_tree_b64, min_len=16, max_len=524288)

    with rls_elevated_scope("app.allow_e2ee_lookup"), transaction.atomic():
        sender_dev, _sender_key = require_active_e2ee_device(
            auth_user_id=auth_user_id,
            device_id=sender_device_id,
        )
        if target_type == E2eeMlsCommit.TargetType.DIRECT_CONVERSATION:
            conv = (
                DirectConversation.objects.select_for_update()
                .filter(id=target_id, status=DirectConversation.Status.ACTIVE)
                .first()
            )
            if conv is None or auth_user_id not in (
                conv.participant_low_auth_id,
                conv.participant_high_auth_id,
            ):
                raise PermissionDenied("Conversation not accessible.")
            peer_uid = (
                conv.participant_high_auth_id
                if conv.participant_low_auth_id == auth_user_id
                else conv.participant_low_auth_id
            )
            if is_blocked_pair(auth_user_id, peer_uid):
                raise PermissionDenied("Conversation blocked.")
            current_ep = conv.current_mls_epoch
            allowed_uids = {conv.participant_low_auth_id, conv.participant_high_auth_id}
            membership_epoch = 1
        elif target_type == E2eeMlsCommit.TargetType.GROUP:
            conv_grp = (
                GroupConversation.objects.select_for_update()
                .filter(id=target_id, is_deleted=False)
                .first()
            )
            if conv_grp is None:
                raise PermissionDenied("Group not found.")
            actor_gp = GroupParticipant.objects.filter(
                group=conv_grp,
                user_auth_user_id=auth_user_id,
                status=GroupParticipant.Status.ACTIVE,
            ).first()
            if actor_gp is None:
                raise PermissionDenied("Active group membership required.")
            current_ep = conv_grp.current_mls_epoch
            allowed_uids = set(
                GroupParticipant.objects.filter(
                    group=conv_grp, status=GroupParticipant.Status.ACTIVE
                ).values_list("user_auth_user_id", flat=True)
            )
            membership_epoch = conv_grp.current_key_epoch
        else:
            raise ValidationError("Invalid MLS commit target_type.")

        if int(expected_epoch) != int(current_ep):
            missed = list_mls_commits(
                target_type=target_type,
                target_id=target_id,
                auth_user_id=auth_user_id,
                after_epoch=max(0, int(expected_epoch)),
            )
            raise E2eeConflictError(
                "epoch_mismatch",
                "Conversation cryptographic epoch advanced; apply pending commits and retry.",
                payload={
                    "current_mls_epoch": current_ep,
                    "missed_commits": missed["commits"],
                },
            )

        new_epoch = current_ep + 1
        snapshot_keys = list(
            E2eeDeviceKey.objects.filter(
                auth_user_id__in=allowed_uids,
                trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                revoked_at__isnull=True,
                device__revoked_at__isnull=True,
            ).order_by("device_id")
        )
        epoch_creds_snapshot = [
            {
                "device_id": str(k.device_id),
                "ciphersuite": k.ciphersuite,
                "signing_public_key_b64": k.signing_public_key_b64,
                "identity_public_key_b64": k.identity_public_key_b64,
                "identity_fingerprint_sha256": k.identity_fingerprint_sha256,
                "key_version": int(k.key_version),
                "proof_signature_b64": k.proof_signature_b64,
                "endorsed_by_device_id": (
                    str(k.endorsed_by_device_id) if k.endorsed_by_device_id else None
                ),
                "endorsement_signature_b64": k.endorsement_signature_b64 or "",
            }
            for k in snapshot_keys
        ]
        if str(sender_dev.id) not in {c["device_id"] for c in epoch_creds_snapshot}:
            epoch_creds_snapshot.append(
                {
                    "device_id": str(sender_dev.id),
                    "ciphersuite": _sender_key.ciphersuite,
                    "signing_public_key_b64": _sender_key.signing_public_key_b64,
                    "identity_public_key_b64": _sender_key.identity_public_key_b64,
                    "identity_fingerprint_sha256": _sender_key.identity_fingerprint_sha256,
                    "key_version": int(_sender_key.key_version),
                    "proof_signature_b64": _sender_key.proof_signature_b64,
                    "endorsed_by_device_id": (
                        str(_sender_key.endorsed_by_device_id)
                        if _sender_key.endorsed_by_device_id
                        else None
                    ),
                    "endorsement_signature_b64": _sender_key.endorsement_signature_b64 or "",
                }
            )
        commit_obj = E2eeMlsCommit.objects.create(
            target_type=target_type,
            direct_conversation=conv if target_type == "direct_conversation" else None,
            group=conv_grp if target_type == "group" else None,
            epoch=new_epoch,
            membership_epoch=membership_epoch,
            commit_kind=(
                commit_kind
                if commit_kind in ("init", "add", "remove", "update", "commit", "rebootstrap")
                else "commit"
            ),
            sender_auth_user_id=auth_user_id,
            sender_device=sender_dev,
            commit_b64=commit_b64,
            ratchet_tree_b64=ratchet_tree_b64 or "",
            epoch_credentials_json=epoch_creds_snapshot,
        )
        if commit_obj.commit_kind == "rebootstrap":
            record_audit_event(
                actor_auth_user_id=auth_user_id,
                event_type="e2ee_mls_rebootstrap",
                event_reference=f"{target_type[:3]}:{str(target_id)[:8]}:ep{new_epoch}",
            )

        created_welcomes: list[E2eeMlsWelcome] = []
        seen_welcome_devs: set[uuid.UUID] = set()
        for w in welcomes or []:
            rec_dev_id = uuid.UUID(str(w["recipient_device_id"]))
            if rec_dev_id in seen_welcome_devs:
                continue
            seen_welcome_devs.add(rec_dev_id)
            rec_key = (
                E2eeDeviceKey.objects.select_related("device")
                .filter(
                    device_id=rec_dev_id,
                    auth_user_id__in=allowed_uids,
                    trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                    revoked_at__isnull=True,
                    device__revoked_at__isnull=True,
                )
                .first()
            )
            if rec_key is None:
                raise PermissionDenied(
                    "Welcome targets a removed member or non-active/revoked device."
                )
            decode_strict_b64(w["welcome_b64"], min_len=16, max_len=262144)
            created_welcomes.append(
                E2eeMlsWelcome.objects.create(
                    commit=commit_obj,
                    recipient_auth_user_id=rec_key.auth_user_id,
                    recipient_device=rec_key.device,
                    target_type=target_type,
                    direct_conversation=conv if target_type == "direct_conversation" else None,
                    group=conv_grp if target_type == "group" else None,
                    epoch=new_epoch,
                    welcome_b64=w["welcome_b64"],
                    ratchet_tree_b64=ratchet_tree_b64 or "",
                )
            )

        commit_now = timezone.now()
        clean_kp_hashes = [
            str(h).strip().lower()
            for h in (consumed_key_package_hashes or [])
            if isinstance(h, str) and len(h.strip()) == 64
        ]
        if clean_kp_hashes:
            E2eeKeyPackage.objects.filter(
                package_hash_sha256__in=clean_kp_hashes,
                auth_user_id__in=allowed_uids,
                is_last_resort=False,
                consumed_at__isnull=True,
            ).update(consumed_at=commit_now, consumed_by_auth_user_id=auth_user_id)
        elif created_welcomes:
            E2eeKeyPackage.objects.filter(
                device_id__in=[w.recipient_device_id for w in created_welcomes],
                reserved_by_auth_user_id=auth_user_id,
                reserved_at__isnull=False,
                is_last_resort=False,
                consumed_at__isnull=True,
            ).update(consumed_at=commit_now, consumed_by_auth_user_id=auth_user_id)

        if target_type == "direct_conversation":
            conv.e2ee_enabled = True
            conv.current_mls_epoch = new_epoch
            conv.mls_rekey_required = False
            conv.save(
                update_fields=[
                    "e2ee_enabled",
                    "current_mls_epoch",
                    "mls_rekey_required",
                    "updated_at",
                ]
            )
        else:
            conv_grp.e2ee_enabled = True
            conv_grp.current_mls_epoch = new_epoch
            conv_grp.mls_rekey_required = False
            conv_grp.save(
                update_fields=[
                    "e2ee_enabled",
                    "current_mls_epoch",
                    "mls_rekey_required",
                    "updated_at",
                ]
            )

    ws_events: list[dict[str, Any]] = []
    commit_payload = {
        "id": str(commit_obj.id),
        "target_type": target_type,
        "target_id": str(target_id),
        "epoch": new_epoch,
        "membership_epoch": membership_epoch,
        "commit_kind": commit_obj.commit_kind,
        "sender_device_id": str(sender_dev.id),
        "commit_b64": commit_obj.commit_b64,
        "ratchet_tree_b64": commit_obj.ratchet_tree_b64,
        "epoch_credentials": commit_obj.epoch_credentials_json or [],
        "created_at": commit_obj.created_at.isoformat(),
    }
    if target_type == "direct_conversation":
        ws_events.append(
            {
                "conversation_id": str(target_id),
                "payload": {"type": "e2ee.commit.created", "commit": commit_payload},
            }
        )
    else:
        ws_events.append(
            {
                "group_id": str(target_id),
                "payload": {"type": "e2ee.commit.created", "commit": commit_payload},
            }
        )
    for w_obj in created_welcomes:
        ws_events.append(
            {
                "target_auth_user_id": str(w_obj.recipient_auth_user_id),
                "payload": {
                    "type": "e2ee.welcome.created",
                    "welcome": {
                        "id": str(w_obj.id),
                        "target_type": target_type,
                        "target_id": str(target_id),
                        "recipient_device_id": str(w_obj.recipient_device_id),
                        "epoch": w_obj.epoch,
                        "welcome_b64": w_obj.welcome_b64,
                        "ratchet_tree_b64": w_obj.ratchet_tree_b64,
                        "created_at": w_obj.created_at.isoformat(),
                    },
                },
            }
        )

    return {
        "commit": commit_payload,
        "welcomes_count": len(created_welcomes),
        "ws_events": ws_events,
    }


def list_mls_commits(
    *,
    target_type: str,
    target_id: uuid.UUID,
    auth_user_id: uuid.UUID,
    after_epoch: int = 0,
) -> dict[str, Any]:
    _require_active_user(auth_user_id)
    if target_type == "direct_conversation":
        conv = DirectConversation.objects.filter(id=target_id).first()
        if conv is None or auth_user_id not in (
            conv.participant_low_auth_id,
            conv.participant_high_auth_id,
        ):
            raise PermissionDenied("Conversation not accessible.")
        qs = E2eeMlsCommit.objects.filter(direct_conversation=conv, epoch__gt=after_epoch)
        current_ep = conv.current_mls_epoch
    else:
        grp = GroupConversation.objects.filter(id=target_id, is_deleted=False).first()
        if grp is None or not GroupParticipant.objects.filter(
            group=grp,
            user_auth_user_id=auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).exists():
            raise PermissionDenied("Group not accessible.")
        qs = E2eeMlsCommit.objects.filter(group=grp, epoch__gt=after_epoch)
        current_ep = grp.current_mls_epoch

    return {
        "target_type": target_type,
        "target_id": str(target_id),
        "current_mls_epoch": current_ep,
        "commits": [
            {
                "id": str(c.id),
                "epoch": c.epoch,
                "membership_epoch": c.membership_epoch,
                "commit_kind": c.commit_kind,
                "sender_device_id": str(c.sender_device_id),
                "commit_b64": c.commit_b64,
                "ratchet_tree_b64": c.ratchet_tree_b64,
                "epoch_credentials": c.epoch_credentials_json or [],
                "created_at": c.created_at.isoformat(),
            }
            for c in qs.order_by("epoch")[:200]
        ],
    }


def list_pending_welcomes_for_device(
    *,
    auth_user_id: uuid.UUID,
    device_id: uuid.UUID,
) -> list[dict[str, Any]]:
    _require_active_user(auth_user_id)
    dev, _ = require_active_e2ee_device(auth_user_id=auth_user_id, device_id=device_id)
    welcomes = (
        E2eeMlsWelcome.objects.filter(
            recipient_auth_user_id=auth_user_id,
            recipient_device=dev,
            acknowledged_at__isnull=True,
        )
        .select_related("direct_conversation", "group")
        .order_by("created_at")[:100]
    )
    active_group_ids = set(
        GroupParticipant.objects.filter(
            user_auth_user_id=auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
        ).values_list("group_id", flat=True)
    )
    out: list[dict[str, Any]] = []
    for w in welcomes:
        if w.target_type == "group" and w.group_id not in active_group_ids:
            continue
        out.append(
            {
                "id": str(w.id),
                "target_type": w.target_type,
                "target_id": str(
                    w.direct_conversation_id
                    if w.target_type == "direct_conversation"
                    else w.group_id
                ),
                "recipient_device_id": str(w.recipient_device_id),
                "epoch": w.epoch,
                "welcome_b64": w.welcome_b64,
                "ratchet_tree_b64": w.ratchet_tree_b64,
                "created_at": w.created_at.isoformat(),
            }
        )
    return out


def acknowledge_welcome(
    *,
    auth_user_id: uuid.UUID,
    device_id: uuid.UUID,
    welcome_id: uuid.UUID,
) -> dict[str, Any]:
    _require_active_user(auth_user_id)
    dev, _ = require_active_e2ee_device(auth_user_id=auth_user_id, device_id=device_id)
    now = timezone.now()
    w = E2eeMlsWelcome.objects.filter(
        id=welcome_id,
        recipient_auth_user_id=auth_user_id,
        recipient_device=dev,
    ).first()
    if w is None:
        raise PermissionDenied("Welcome message not found for this device.")
    if w.acknowledged_at is None:
        w.acknowledged_at = now
        w.save(update_fields=["acknowledged_at"])
    return {"id": str(w.id), "acknowledged_at": w.acknowledged_at.isoformat()}


def store_or_get_encrypted_backup(
    *,
    auth_user_id: uuid.UUID,
    method: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    _require_active_user(auth_user_id)
    if method == "GET":
        b = E2eeEncryptedBackup.objects.filter(auth_user_id=auth_user_id).first()
        if b is None:
            return None
        return {
            "wrapping_alg": b.wrapping_alg,
            "kdf_salt_b64": b.kdf_salt_b64,
            "kdf_iterations": b.kdf_iterations,
            "nonce_b64": b.nonce_b64,
            "ciphertext_b64": b.ciphertext_b64,
            "backup_version": b.backup_version,
            "updated_at": b.updated_at.isoformat(),
        }
    if method == "DELETE":
        E2eeEncryptedBackup.objects.filter(auth_user_id=auth_user_id).delete()
        return {"deleted": True}
    if payload is None:
        raise ValidationError("Encrypted backup payload is required.")
    decode_strict_b64(payload["kdf_salt_b64"], min_len=16, max_len=64)
    decode_strict_b64(payload["nonce_b64"], min_len=12, max_len=32)
    decode_strict_b64(payload["ciphertext_b64"], min_len=16, max_len=524288)
    iters = int(payload.get("kdf_iterations") or 600_000)
    if iters < 600_000:
        raise ValidationError("PBKDF2 iterations must be at least 600,000.")
    bver = int(payload.get("backup_version") or 1)
    if bver not in BACKUP_SUPPORTED_VERSIONS:
        raise ValidationError("Unsupported backup_version (expected 1 or 2).")
    obj, _ = E2eeEncryptedBackup.objects.update_or_create(
        auth_user_id=auth_user_id,
        defaults={
            "wrapping_alg": "PBKDF2-SHA256-AES-256-GCM",
            "kdf_salt_b64": payload["kdf_salt_b64"],
            "kdf_iterations": iters,
            "nonce_b64": payload["nonce_b64"],
            "ciphertext_b64": payload["ciphertext_b64"],
            "backup_version": bver,
        },
    )
    return {
        "wrapping_alg": obj.wrapping_alg,
        "kdf_iterations": obj.kdf_iterations,
        "backup_version": obj.backup_version,
        "updated_at": obj.updated_at.isoformat(),
    }


def store_call_sframe_key_envelopes(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    sender_device_id: uuid.UUID,
    key_epoch: int,
    mls_epoch: int,
    envelopes: list[dict[str, str]],
    expected_sframe_key_epoch: int | None = None,
) -> dict[str, Any]:
    """
    Store encrypted SFrame call audio key envelopes per active non-revoked participant device.
    Enforces strict monotonic compare-and-set on key_epoch and never exposes raw media keys.
    """
    _require_active_user(actor_auth_user_id)
    if key_epoch < 1:
        raise ValidationError("key_epoch must be positive.")

    with rls_elevated_scope("app.allow_e2ee_lookup"), transaction.atomic():
        sender_dev, _ = require_active_e2ee_device(
            auth_user_id=actor_auth_user_id,
            device_id=sender_device_id,
        )
        call = AudioCall.objects.select_for_update().filter(id=call_id).first()
        if call is None or call.status in AudioCall.TERMINAL_STATUSES:
            raise PermissionDenied("Active audio call not accessible.")
        if call.call_scope == AudioCall.Scope.INDIVIDUAL and call.callee_auth_user_id is not None:
            if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
                raise PermissionDenied("Call is unavailable due to safety restrictions.")

        actor_part = AudioCallParticipant.objects.filter(
            call=call,
            auth_user_id=actor_auth_user_id,
        ).first()
        if (
            actor_part is None
            or actor_part.state
            in (
                AudioCallParticipant.State.REMOVED,
                AudioCallParticipant.State.DECLINED,
                AudioCallParticipant.State.LEFT,
            )
            or (call.call_scope == AudioCall.Scope.GROUP and not actor_part.is_active)
        ):
            raise PermissionDenied("Only active call participants may distribute call E2EE keys.")

        if (
            expected_sframe_key_epoch is not None
            and int(expected_sframe_key_epoch) != int(call.sframe_key_epoch)
        ) or int(key_epoch) <= int(call.sframe_key_epoch):
            raise E2eeConflictError(
                "call_key_epoch_conflict",
                "Call audio SFrame key epoch changed concurrently; fetch latest epoch keys.",
                payload={"sframe_key_epoch": call.sframe_key_epoch},
            )

        if call.call_scope == AudioCall.Scope.GROUP:
            # F-13: Group SFrame epochs cover ONLY currently joined active participants, never
            # pre-join INVITED/RINGING members who haven't joined yet.
            active_parts = list(AudioCallParticipant.objects.filter(call=call, is_active=True))
        else:
            active_parts = list(
                AudioCallParticipant.objects.filter(call=call).exclude(
                    state__in=[
                        AudioCallParticipant.State.REMOVED,
                        AudioCallParticipant.State.DECLINED,
                        AudioCallParticipant.State.LEFT,
                        AudioCallParticipant.State.MISSED,
                    ]
                )
            )
        eligible_uids = {p.auth_user_id for p in active_parts}
        blocked = get_blocked_peer_ids(actor_auth_user_id)
        eligible_uids -= blocked
        eligible_uids.add(actor_auth_user_id)

        if call.call_scope == AudioCall.Scope.GROUP and call.group_conversation_id:
            active_grp_uids = set(
                GroupParticipant.objects.filter(
                    group_id=call.group_conversation_id,
                    status=GroupParticipant.Status.ACTIVE,
                ).values_list("user_auth_user_id", flat=True)
            )
            eligible_uids &= active_grp_uids

        stored_events: list[dict[str, Any]] = []
        seen_rec_devs: set[uuid.UUID] = set()
        for env in envelopes:
            rec_dev_id = uuid.UUID(str(env["recipient_device_id"]))
            if rec_dev_id in seen_rec_devs:
                continue
            seen_rec_devs.add(rec_dev_id)
            rec_key = (
                E2eeDeviceKey.objects.select_related("device")
                .filter(
                    device_id=rec_dev_id,
                    auth_user_id__in=eligible_uids,
                    trust_state=E2eeDeviceKey.TrustState.ACTIVE,
                    revoked_at__isnull=True,
                    device__revoked_at__isnull=True,
                )
                .first()
            )
            if rec_key is None:
                raise PermissionDenied(
                    "Call key target device is unauthorized, blocked, or revoked."
                )
            decode_strict_b64(env["ciphertext_b64"], min_len=16, max_len=65536)
            try:
                AudioCallE2eeKeyEnvelope.objects.create(
                    call=call,
                    sender_auth_user_id=actor_auth_user_id,
                    sender_device=sender_dev,
                    recipient_auth_user_id=rec_key.auth_user_id,
                    recipient_device=rec_key.device,
                    key_epoch=key_epoch,
                    mls_epoch=mls_epoch,
                    ciphertext_b64=env["ciphertext_b64"],
                )
            except IntegrityError as exc:
                raise E2eeConflictError(
                    "call_key_epoch_conflict",
                    "Concurrent call key epoch conflict.",
                    payload={"sframe_key_epoch": call.sframe_key_epoch},
                ) from exc

            stored_events.append(
                {
                    "target_auth_user_id": str(rec_key.auth_user_id),
                    "payload": {
                        "type": "call.e2ee_key",
                        "call_id": str(call.id),
                        "call_scope": call.call_scope,
                        "key_epoch": key_epoch,
                        "mls_epoch": mls_epoch,
                        "sender_device_id": str(sender_dev.id),
                        "recipient_device_id": str(rec_key.device_id),
                        "ciphertext_b64": env["ciphertext_b64"],
                    },
                }
            )

        call.encryption_mode = AudioCall.EncryptionMode.SFRAME_E2EE_V1
        call.sframe_key_epoch = key_epoch
        call.save(update_fields=["encryption_mode", "sframe_key_epoch", "updated_at"])

    return {
        "call_id": str(call.id),
        "encryption_mode": call.encryption_mode,
        "sframe_key_epoch": call.sframe_key_epoch,
        "delivered_count": len(seen_rec_devs),
        "ws_events": stored_events,
    }


def list_call_sframe_key_envelopes(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    device_id: uuid.UUID,
) -> dict[str, Any]:
    _require_active_user(actor_auth_user_id)
    dev, _ = require_active_e2ee_device(auth_user_id=actor_auth_user_id, device_id=device_id)
    call = AudioCall.objects.filter(id=call_id).first()
    if call is None or call.status in AudioCall.TERMINAL_STATUSES:
        raise PermissionDenied("Active audio call not found.")
    if call.call_scope == AudioCall.Scope.INDIVIDUAL and call.callee_auth_user_id is not None:
        if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
            raise PermissionDenied("Call audio E2EE keys unavailable.")
    part = AudioCallParticipant.objects.filter(
        call=call,
        auth_user_id=actor_auth_user_id,
    ).first()
    if (
        part is None
        or part.state
        in (
            AudioCallParticipant.State.REMOVED,
            AudioCallParticipant.State.DECLINED,
            AudioCallParticipant.State.LEFT,
            AudioCallParticipant.State.MISSED,
        )
        or (call.call_scope == AudioCall.Scope.GROUP and not part.is_active)
    ):
        raise PermissionDenied("Call audio E2EE keys unavailable.")

    if call.call_scope == AudioCall.Scope.GROUP and call.group_conversation_id:
        if not GroupParticipant.objects.filter(
            group_id=call.group_conversation_id,
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).exists():
            raise PermissionDenied("Active group membership required.")

    if call.sframe_key_epoch < 1:
        return {
            "call_id": str(call.id),
            "encryption_mode": call.encryption_mode,
            "sframe_required": bool(call.sframe_required),
            "sframe_key_epoch": call.sframe_key_epoch,
            "envelopes": [],
        }

    envs = AudioCallE2eeKeyEnvelope.objects.filter(
        call=call,
        recipient_auth_user_id=actor_auth_user_id,
        recipient_device=dev,
        key_epoch=call.sframe_key_epoch,
    ).order_by("key_epoch")
    return {
        "call_id": str(call.id),
        "encryption_mode": call.encryption_mode,
        "sframe_required": bool(call.sframe_required),
        "sframe_key_epoch": call.sframe_key_epoch,
        "envelopes": [
            {
                "key_epoch": e.key_epoch,
                "mls_epoch": e.mls_epoch,
                "sender_device_id": str(e.sender_device_id),
                "recipient_device_id": str(e.recipient_device_id),
                "ciphertext_b64": e.ciphertext_b64,
                "created_at": e.created_at.isoformat(),
            }
            for e in envs
        ],
    }


def consume_device_provision_envelope(
    *,
    auth_user_id: uuid.UUID,
    device_id: uuid.UUID,
) -> dict[str, Any] | None:
    """Fetch & mark consumed the latest valid client-encrypted device provisioning envelope."""
    _require_active_user(auth_user_id)
    now = timezone.now()
    with transaction.atomic():
        dev, _ = require_active_e2ee_device(auth_user_id=auth_user_id, device_id=device_id)
        env = (
            E2eeDeviceProvisionEnvelope.objects.select_for_update()
            .filter(
                owner_auth_user_id=auth_user_id,
                target_device=dev,
                consumed_at__isnull=True,
                expires_at__gt=now,
            )
            .order_by("-created_at")
            .first()
        )
        if env is None:
            return None
        env.consumed_at = now
        env.save(update_fields=["consumed_at"])
        return {
            "id": str(env.id),
            "approving_device_id": str(env.approving_device_id),
            "target_device_id": str(env.target_device_id),
            "ephemeral_public_key_b64": env.ephemeral_public_key_b64,
            "nonce_b64": env.nonce_b64,
            "ciphertext_b64": env.ciphertext_b64,
            "signature_b64": env.signature_b64,
            "created_at": env.created_at.isoformat(),
        }


def validate_e2ee_message_submission(
    *,
    scope_obj: Any,
    sender_auth_user_id: uuid.UUID,
    content: str,
    encryption_version: int,
    mls_epoch: int | None,
    sender_device_id: uuid.UUID | None,
    ciphertext_b64: str,
    existing_message_encrypted: bool = False,
) -> tuple[int, int | None, uuid.UUID | None, str]:
    """
    Validate zero-plaintext, anti-downgrade, active-device trust, and strict MLS epoch invariants.
    Shared by both DirectMessage and GroupMessage send/edit flows.
    """
    if encryption_version not in (0, 1):
        raise ValidationError("Unsupported encryption_version (must be 0 or 1).")

    if (
        getattr(scope_obj, "e2ee_enabled", False) or existing_message_encrypted
    ) and encryption_version < 1:
        raise E2eeConflictError(
            "e2ee_downgrade_rejected",
            "Plaintext messages are prohibited once end-to-end encryption is active.",
            payload={"current_mls_epoch": int(getattr(scope_obj, "current_mls_epoch", 0))},
        )

    if encryption_version == 0:
        if mls_epoch is not None or (ciphertext_b64 or "").strip():
            raise ValidationError(
                "Unencrypted messages cannot include mls_epoch or ciphertext_b64."
            )
        return 0, None, None, ""

    if not getattr(scope_obj, "e2ee_enabled", False) or int(
        getattr(scope_obj, "current_mls_epoch", 0)
    ) < 1:
        raise E2eeConflictError(
            "e2ee_not_initialized",
            "Initialize the MLS epoch before sending encrypted messages.",
            payload={"current_mls_epoch": int(getattr(scope_obj, "current_mls_epoch", 0))},
        )

    if getattr(scope_obj, "mls_rekey_required", False):
        raise E2eeConflictError(
            "rekey_required",
            "Membership or device trust changed; commit an MLS rekey before sending.",
            payload={"current_mls_epoch": int(getattr(scope_obj, "current_mls_epoch", 0))},
        )

    if (content or "") != "":
        raise ValidationError(
            "Plaintext 'content' must remain empty when sending end-to-end encrypted payloads."
        )

    if sender_device_id is None:
        raise ValidationError("Active 'sender_device_id' is required for encrypted messages.")

    require_active_e2ee_device(auth_user_id=sender_auth_user_id, device_id=sender_device_id)

    current_ep = int(getattr(scope_obj, "current_mls_epoch", 0))
    if mls_epoch is None or int(mls_epoch) != current_ep:
        raise E2eeConflictError(
            "epoch_mismatch",
            "MLS cryptographic epoch advanced; synchronize pending commits and retry.",
            payload={"current_mls_epoch": current_ep},
        )

    clean_ct = (ciphertext_b64 or "").strip()
    try:
        decode_strict_b64(clean_ct, min_len=24, max_len=49152)
    except ValueError as exc:
        raise ValidationError(f"Invalid ciphertext_b64 payload: {exc}") from exc

    return 1, current_ep, sender_device_id, clean_ct

