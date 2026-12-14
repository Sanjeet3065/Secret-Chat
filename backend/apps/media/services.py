"""Domain services for authorized media uploads, sanitization, download signing & orphan cleanup."""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.services import record_audit_event
from apps.common.db_context import rls_elevated_scope
from apps.contacts.services import is_blocked_pair
from apps.groups.models import (
    GroupConversation,
    GroupMembershipAuditEvent,
    GroupMessageUserHide,
    GroupParticipant,
)
from apps.media.models import MediaAttachment
from apps.media.scanner import evaluate_media_scan
from apps.media.storage import (
    StorageError,
    StorageObjectNotFoundError,
    StorageUnavailableError,
    get_storage_gateway,
)
from apps.media.validators import (
    get_category_max_size_bytes,
    get_download_disposition,
    validate_and_process_uploaded_bytes,
    validate_upload_declaration,
)
from apps.messaging.models import DirectConversation, MessageUserHide
from apps.profiles.models import UserProfile

logger = logging.getLogger(__name__)

_FULL_INSPECT_MAX_BYTES = 16 * 1024 * 1024
_PREFIX_INSPECT_BYTES = 65_536


def format_reply_excerpt(raw_content: str, message_type: str) -> str:
    """Return non-empty reply preview text for captions or media-only messages."""
    clean = (raw_content or "").strip()
    if clean:
        return clean[:120]
    if message_type and message_type != "text":
        return f"[{message_type.replace('_', ' ').title()}]"
    return ""


def parse_ws_attachment_ids(raw_val: Any) -> list[uuid.UUID]:
    """Validate optional `attachment_ids` array passed in a WebSocket send frame."""
    if raw_val is None:
        return []
    if not isinstance(raw_val, list):
        raise ValidationError("'attachment_ids' must be a list of attachment UUIDs.")
    max_per_msg = int(getattr(settings, "MEDIA_MAX_ATTACHMENTS_PER_MESSAGE", 10))
    if len(raw_val) > max_per_msg:
        raise ValidationError(f"At most {max_per_msg} attachments can be attached per message.")
    parsed: list[uuid.UUID] = []
    for item in raw_val:
        if not isinstance(item, str) or not item.strip():
            raise ValidationError("Each attachment ID must be a valid UUID string.")
        try:
            parsed.append(uuid.UUID(item.strip()))
        except ValueError as exc:
            raise ValidationError("Invalid attachment UUID format.") from exc
    return list(dict.fromkeys(parsed))


def derive_message_type_for_attachments(
    clean_content: str, attachments: list[MediaAttachment]
) -> str:
    """Determine canonical DirectMessage/GroupMessage `message_type` for persisted attachments."""
    if not attachments:
        return "text"
    if len(attachments) == 1 and not clean_content:
        return attachments[0].media_category
    return "media"


def fetch_serialized_attachments_map(
    *,
    direct_message_ids: list[uuid.UUID] | None = None,
    group_message_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Batch-load serialized non-deleted attachments mapped by parent message ID."""
    mapping: dict[uuid.UUID, list[dict[str, Any]]] = {}
    if direct_message_ids:
        qs = (
            MediaAttachment.objects.filter(direct_message_id__in=direct_message_ids)
            .exclude(status=MediaAttachment.Status.DELETED)
            .order_by("created_at")
        )
        for att in qs:
            if att.direct_message_id is not None:
                mapping.setdefault(att.direct_message_id, []).append(serialize_attachment_dto(att))
    elif group_message_ids:
        qs = (
            MediaAttachment.objects.filter(group_message_id__in=group_message_ids)
            .exclude(status=MediaAttachment.Status.DELETED)
            .order_by("created_at")
        )
        for att in qs:
            if att.group_message_id is not None:
                mapping.setdefault(att.group_message_id, []).append(serialize_attachment_dto(att))
    return mapping


def serialize_attachment_dto(att: MediaAttachment) -> dict[str, Any]:
    """Serialize attachment metadata without exposing internal storage keys or uploader IDs."""
    return {
        "id": str(att.id),
        "target_type": att.target_type,
        "media_category": att.media_category,
        "original_filename": att.original_filename,
        "file_extension": att.file_extension,
        "mime_type": att.detected_mime_type or att.declared_mime_type,
        "size_bytes": (
            att.actual_size_bytes if att.actual_size_bytes is not None else att.declared_size_bytes
        ),
        "width": att.width,
        "height": att.height,
        "duration_ms": (
            None
            if att.encryption_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
            else att.duration_ms
        ),
        "status": att.status,
        "scan_status": att.scan_status,
        "exif_stripped": att.exif_stripped,
        "has_thumbnail": bool(att.thumbnail_object_key),
        "encryption_scheme": att.encryption_scheme,
        "key_epoch": att.key_epoch,
        "client_crypto_header": att.client_crypto_header,
        "failure_reason": att.failure_reason
        if att.status
        in {
            MediaAttachment.Status.FAILED,
            MediaAttachment.Status.REJECTED,
        }
        else "",
        "created_at": att.created_at.isoformat(),
        "ready_at": att.ready_at.isoformat() if att.ready_at else None,
    }


def _require_active_profile(auth_user_id: uuid.UUID) -> UserProfile:
    prof = UserProfile.objects.filter(auth_user_id=auth_user_id).first()
    if prof is None or prof.account_status != UserProfile.AccountStatus.ACTIVE:
        raise PermissionDenied("Active account is required for media operations.")
    return prof


def _authorize_upload_target(
    *,
    target_type: str,
    target_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> tuple[DirectConversation | None, GroupConversation | None]:
    _require_active_profile(actor_auth_user_id)

    if target_type == MediaAttachment.TargetType.DIRECT_CONVERSATION:
        conv = DirectConversation.objects.filter(id=target_id).first()
        if conv is None or conv.status != DirectConversation.Status.ACTIVE:
            raise PermissionDenied("Conversation not found or unavailable.")
        if actor_auth_user_id not in {
            conv.participant_low_auth_id,
            conv.participant_high_auth_id,
        }:
            raise PermissionDenied("You are not a participant of this conversation.")
        peer_uid = (
            conv.participant_high_auth_id
            if conv.participant_low_auth_id == actor_auth_user_id
            else conv.participant_low_auth_id
        )
        peer_prof = UserProfile.objects.filter(auth_user_id=peer_uid).first()
        if peer_prof is None or peer_prof.account_status != UserProfile.AccountStatus.ACTIVE:
            raise PermissionDenied("Conversation recipient is unavailable.")
        if is_blocked_pair(actor_auth_user_id, peer_uid):
            raise PermissionDenied("Media upload is not permitted in this conversation.")
        return conv, None

    if target_type in {MediaAttachment.TargetType.GROUP, MediaAttachment.TargetType.GROUP_PHOTO}:
        group = GroupConversation.objects.filter(id=target_id, is_deleted=False).first()
        if group is None:
            raise PermissionDenied("Group not found or access denied.")
        gp = GroupParticipant.objects.filter(
            group=group,
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).first()
        if gp is None:
            raise PermissionDenied("Active group membership is required.")
        if (
            target_type == MediaAttachment.TargetType.GROUP_PHOTO
            and group.who_can_edit_info != GroupConversation.PermissionScope.ALL_MEMBERS
            and gp.role != GroupParticipant.Role.ADMIN
        ):
            raise PermissionDenied("Only group administrators may update the group photo.")
        return None, group

    raise ValidationError("Invalid media target type.")


def _build_opaque_object_key(*, target_type: str, extension: str) -> str:
    prefix = "gp" if target_type == MediaAttachment.TargetType.GROUP_PHOTO else "m"
    return f"{prefix}/{uuid.uuid4()}/{uuid.uuid4()}.{extension}"


def _build_opaque_thumb_key(*, target_type: str) -> str:
    prefix = "gpt" if target_type == MediaAttachment.TargetType.GROUP_PHOTO else "t"
    return f"{prefix}/{uuid.uuid4()}/{uuid.uuid4()}.webp"


def _bucket_for_target(target_type: str) -> str:
    if target_type == MediaAttachment.TargetType.GROUP_PHOTO:
        return str(
            getattr(settings, "SUPABASE_STORAGE_BUCKET_GROUP_PHOTOS", "private-group-photos")
        )
    return str(getattr(settings, "SUPABASE_STORAGE_BUCKET_MEDIA", "private-media"))


def create_upload_session(
    *,
    uploader_auth_user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    media_category: str,
    filename: str = "encrypted.bin",
    declared_mime_type: str = "application/octet-stream",
    size_bytes: int,
    client_upload_id: str = "",
    duration_ms: int | None = None,
    encryption_scheme: str = MediaAttachment.EncryptionScheme.SERVER_MANAGED_STORAGE,
    ciphertext_sha256: str = "",
    has_encrypted_thumbnail: bool = False,
    thumbnail_size_bytes: int | None = None,
    client_exif_stripped: bool = True,
) -> dict[str, Any]:
    """Validate upload permission/metadata, persist PENDING_UPLOAD record & sign upload URL."""
    conv, group = _authorize_upload_target(
        target_type=target_type,
        target_id=target_id,
        actor_auth_user_id=uploader_auth_user_id,
    )
    is_e2ee_target = bool(
        (conv is not None and conv.e2ee_enabled) or (group is not None and group.e2ee_enabled)
    )
    if (
        is_e2ee_target
        and target_type != MediaAttachment.TargetType.GROUP_PHOTO
        and encryption_scheme != MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
    ):
        raise ValidationError(
            "Plaintext media uploads are prohibited once end-to-end encryption is active."
        )

    is_client_e2ee = encryption_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
    if is_client_e2ee:
        if target_type == MediaAttachment.TargetType.GROUP_PHOTO:
            raise ValidationError("Group photos cannot use client_e2ee_aes_gcm.")
        max_allowed = get_category_max_size_bytes(media_category)
        if int(size_bytes) < 28 or int(size_bytes) > max_allowed:
            raise ValidationError(
                f"Encrypted blob size must be between 28 bytes and {max_allowed} bytes."
            )
        clean_hash = (ciphertext_sha256 or "").strip().lower()
        if len(clean_hash) != 64:
            raise ValidationError("ciphertext_sha256 (64 hex chars) is required for E2EE upload.")
        int(clean_hash, 16)
        stored_category = media_category
        stored_filename = "encrypted.bin"
        stored_ext = "bin"
        stored_mime = "application/octet-stream"
        crypto_header: dict[str, Any] = {
            "alg": "AES-256-GCM",
            "ciphertext_sha256": clean_hash,
            "has_encrypted_thumbnail": bool(has_encrypted_thumbnail),
            "exif_stripped": bool(client_exif_stripped),
        }
        if has_encrypted_thumbnail and thumbnail_size_bytes is not None:
            crypto_header["thumbnail_size_bytes"] = int(thumbnail_size_bytes)
        effective_duration_ms = None
        effective_exif_stripped = bool(client_exif_stripped)
    else:
        spec = validate_upload_declaration(
            media_category=media_category,
            filename=filename,
            declared_mime_type=declared_mime_type,
            size_bytes=size_bytes,
        )
        stored_category = spec.media_category
        stored_filename = spec.normalized_filename
        stored_ext = spec.extension
        stored_mime = spec.canonical_mime_type
        crypto_header = {}
        effective_duration_ms = duration_ms
        effective_exif_stripped = False

    clean_cid = (client_upload_id or "").strip()[:64] or str(uuid.uuid4())
    gateway = get_storage_gateway()
    ttl = int(getattr(settings, "MEDIA_SIGNED_UPLOAD_TTL_SECONDS", 300))
    now = timezone.now()
    expires_at = now + timedelta(seconds=ttl)

    existing = MediaAttachment.objects.filter(
        uploader_auth_user_id=uploader_auth_user_id,
        client_upload_id=clean_cid,
    ).first()
    if existing is not None:
        if (
            existing.target_type != target_type
            or (conv is not None and existing.direct_conversation_id != conv.id)
            or (group is not None and existing.group_id != group.id)
        ):
            raise ValidationError("client_upload_id is already bound to another target.")
        if existing.status in {
            MediaAttachment.Status.PENDING_UPLOAD,
            MediaAttachment.Status.READY,
            MediaAttachment.Status.PENDING_SCAN,
        }:
            if (
                existing.status == MediaAttachment.Status.PENDING_UPLOAD
                and existing.upload_expires_at > now
            ):
                signed = gateway.create_signed_upload_url(
                    bucket=existing.bucket_name,
                    key=existing.storage_object_key,
                    expires_in=ttl,
                )
                resp_payload: dict[str, Any] = {
                    "attachment": serialize_attachment_dto(existing),
                    "upload": {
                        "method": signed.method,
                        "url": signed.url,
                        "token": signed.token,
                        "headers": signed.headers,
                        "expires_at": existing.upload_expires_at.isoformat(),
                    },
                }
                if existing.thumbnail_object_key:
                    thumb_signed = gateway.create_signed_upload_url(
                        bucket=existing.thumbnail_bucket or existing.bucket_name,
                        key=existing.thumbnail_object_key,
                        expires_in=ttl,
                    )
                    resp_payload["thumbnail_upload"] = {
                        "method": thumb_signed.method,
                        "url": thumb_signed.url,
                        "token": thumb_signed.token,
                        "headers": thumb_signed.headers,
                        "expires_at": existing.upload_expires_at.isoformat(),
                    }
                return resp_payload
            if existing.status in {
                MediaAttachment.Status.READY,
                MediaAttachment.Status.PENDING_SCAN,
            }:
                return {
                    "attachment": serialize_attachment_dto(existing),
                    "upload": None,
                }
        raise ValidationError("Upload session cannot be reused; request a new upload session.")

    bucket = _bucket_for_target(target_type)
    object_key = _build_opaque_object_key(target_type=target_type, extension=stored_ext)
    signed = gateway.create_signed_upload_url(bucket=bucket, key=object_key, expires_in=ttl)

    thumb_bucket = ""
    thumb_key: str | None = None
    thumb_signed_payload: dict[str, Any] | None = None
    if is_client_e2ee and has_encrypted_thumbnail:
        thumb_bucket = bucket
        thumb_key = f"t/{uuid.uuid4()}/{uuid.uuid4()}.bin"
        t_signed = gateway.create_signed_upload_url(
            bucket=thumb_bucket, key=thumb_key, expires_in=ttl
        )
        thumb_signed_payload = {
            "method": t_signed.method,
            "url": t_signed.url,
            "token": t_signed.token,
            "headers": t_signed.headers,
            "expires_at": expires_at.isoformat(),
        }

    try:
        att = MediaAttachment.objects.create(
            uploader_auth_user_id=uploader_auth_user_id,
            target_type=target_type,
            direct_conversation=conv,
            group=group,
            client_upload_id=clean_cid,
            bucket_name=bucket,
            storage_object_key=object_key,
            thumbnail_bucket=thumb_bucket,
            thumbnail_object_key=thumb_key,
            media_category=stored_category,
            original_filename=stored_filename,
            file_extension=stored_ext,
            declared_mime_type=stored_mime,
            declared_size_bytes=size_bytes,
            duration_ms=effective_duration_ms,
            encryption_scheme=encryption_scheme,
            client_crypto_header=crypto_header,
            exif_stripped=effective_exif_stripped,
            status=MediaAttachment.Status.PENDING_UPLOAD,
            scan_status=MediaAttachment.ScanStatus.PENDING,
            upload_expires_at=expires_at,
        )
    except IntegrityError as exc:
        raise ValidationError("Duplicate upload session request; please retry cleanly.") from exc

    record_audit_event(
        actor_auth_user_id=uploader_auth_user_id,
        event_type="media.upload_authorized",
        event_reference=str(att.id)[:16],
    )
    out: dict[str, Any] = {
        "attachment": serialize_attachment_dto(att),
        "upload": {
            "method": signed.method,
            "url": signed.url,
            "token": signed.token,
            "headers": signed.headers,
            "expires_at": expires_at.isoformat(),
        },
    }
    if thumb_signed_payload is not None:
        out["thumbnail_upload"] = thumb_signed_payload
    return out


def _cleanup_storage_blobs(att: MediaAttachment) -> None:
    gateway = get_storage_gateway()
    try:
        gateway.delete_objects(bucket=att.bucket_name, keys=[att.storage_object_key])
    except StorageError:
        pass
    if att.thumbnail_object_key:
        try:
            gateway.delete_objects(
                bucket=att.thumbnail_bucket or att.bucket_name,
                keys=[att.thumbnail_object_key],
            )
        except StorageError:
            pass


def complete_upload_session(
    *,
    attachment_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Verify uploaded object metadata & content, strip image EXIF, scan & mark READY."""
    with transaction.atomic():
        att = MediaAttachment.objects.select_for_update().filter(id=attachment_id).first()
        if att is None or att.uploader_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Upload session not found or access denied.")

        if att.status in {MediaAttachment.Status.READY, MediaAttachment.Status.PENDING_SCAN}:
            return {
                "attachment": serialize_attachment_dto(att),
                "rejected": False,
                "error_detail": "",
                "group_photo_updated": False,
                "group_id": str(att.group_id) if att.group_id else None,
            }

        def _rejected_result(detail: str) -> dict[str, Any]:
            # Return cleanly so the enclosing rls_user_atomic() commits REJECTED/FAILED/EXPIRED
            # status and failure_reason instead of rolling the row back to pending_upload.
            return {
                "attachment": serialize_attachment_dto(att),
                "rejected": True,
                "error_detail": detail,
                "group_photo_updated": False,
                "group_id": str(att.group_id) if att.group_id else None,
                "conversation_id": (
                    str(att.direct_conversation_id) if att.direct_conversation_id else None
                ),
            }

        if att.status in {
            MediaAttachment.Status.DELETED,
            MediaAttachment.Status.REJECTED,
            MediaAttachment.Status.EXPIRED,
            MediaAttachment.Status.FAILED,
        }:
            raise ValidationError("Upload session is no longer active.")

        target_id = att.direct_conversation_id or att.group_id
        if target_id is None:
            raise PermissionDenied("Upload target missing.")
        _authorize_upload_target(
            target_type=att.target_type,
            target_id=target_id,
            actor_auth_user_id=actor_auth_user_id,
        )

        now = timezone.now()
        if now > att.upload_expires_at:
            att.status = MediaAttachment.Status.EXPIRED
            att.failure_reason = "Upload session expired before completion."
            att.save(update_fields=["status", "failure_reason", "updated_at"])
            _cleanup_storage_blobs(att)
            return _rejected_result("Upload session has expired.")

        gateway = get_storage_gateway()
        try:
            obj_info = gateway.head_object(bucket=att.bucket_name, key=att.storage_object_key)
        except StorageObjectNotFoundError:
            att.status = MediaAttachment.Status.FAILED
            att.failure_reason = "Uploaded object was not found in storage."
            att.save(update_fields=["status", "failure_reason", "updated_at"])
            return _rejected_result("Uploaded file has not arrived in storage yet.")

        max_allowed = get_category_max_size_bytes(att.media_category)
        if obj_info.size_bytes <= 0 or obj_info.size_bytes > max_allowed:
            att.status = MediaAttachment.Status.REJECTED
            att.failure_reason = "Stored file size is invalid or exceeds limit."
            att.save(update_fields=["status", "failure_reason", "updated_at"])
            _cleanup_storage_blobs(att)
            return _rejected_result(att.failure_reason)

        if obj_info.size_bytes != att.declared_size_bytes:
            att.status = MediaAttachment.Status.REJECTED
            att.failure_reason = "Uploaded file size mismatch."
            att.save(update_fields=["status", "failure_reason", "updated_at"])
            _cleanup_storage_blobs(att)
            return _rejected_result(
                "Uploaded file size does not match authorized upload session."
            )

        att.status = MediaAttachment.Status.UPLOADED
        att.uploaded_at = now
        att.save(update_fields=["status", "uploaded_at", "updated_at"])

        if att.encryption_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM:
            if obj_info.size_bytes < 28:
                att.status = MediaAttachment.Status.REJECTED
                att.failure_reason = "Encrypted blob is smaller than AES-GCM minimum framing."
                att.save(update_fields=["status", "failure_reason", "updated_at"])
                _cleanup_storage_blobs(att)
                return _rejected_result(att.failure_reason)
            try:
                cipher_bytes = gateway.download_bytes(
                    bucket=att.bucket_name,
                    key=att.storage_object_key,
                    max_bytes=max_allowed,
                )
            except StorageError as exc:
                att.status = MediaAttachment.Status.REJECTED
                att.failure_reason = "Failed to verify encrypted object integrity."
                att.save(update_fields=["status", "failure_reason", "updated_at"])
                _cleanup_storage_blobs(att)
                if isinstance(exc, StorageUnavailableError):
                    raise
                return _rejected_result(att.failure_reason)

            actual_sha = hashlib.sha256(cipher_bytes).hexdigest()
            declared_sha = str(att.client_crypto_header.get("ciphertext_sha256") or "").lower()
            if not declared_sha or not hmac.compare_digest(actual_sha, declared_sha):
                att.status = MediaAttachment.Status.REJECTED
                att.failure_reason = "Encrypted attachment SHA-256 digest mismatch."
                att.save(update_fields=["status", "failure_reason", "updated_at"])
                _cleanup_storage_blobs(att)
                return _rejected_result(att.failure_reason)

            if att.thumbnail_object_key:
                try:
                    t_info = gateway.head_object(
                        bucket=att.thumbnail_bucket or att.bucket_name,
                        key=att.thumbnail_object_key,
                    )
                    if t_info.size_bytes < 28 or t_info.size_bytes > 2 * 1024 * 1024:
                        raise ValidationError("Encrypted thumbnail size invalid.")
                    expected_t_size = att.client_crypto_header.get("thumbnail_size_bytes")
                    if expected_t_size is not None and int(expected_t_size) != t_info.size_bytes:
                        raise ValidationError("Encrypted thumbnail size mismatch.")
                except (StorageError, ValidationError) as exc:
                    att.status = MediaAttachment.Status.REJECTED
                    att.failure_reason = "Encrypted thumbnail verification failed."
                    att.save(update_fields=["status", "failure_reason", "updated_at"])
                    _cleanup_storage_blobs(att)
                    if isinstance(exc, StorageUnavailableError):
                        raise
                    return _rejected_result(att.failure_reason)

            att.detected_mime_type = "application/octet-stream"
            att.actual_size_bytes = len(cipher_bytes)
            att.sha256_hex = actual_sha
            att.exif_stripped = bool(att.client_crypto_header.get("exif_stripped", True))
            att.scan_status = MediaAttachment.ScanStatus.SKIPPED_NO_SCANNER
            att.status = MediaAttachment.Status.READY
            att.failure_reason = ""
            att.ready_at = now
            att.save()
            record_audit_event(
                actor_auth_user_id=actor_auth_user_id,
                event_type="media.upload_completed",
                event_reference=f"{str(att.id)[:12]}:e2ee_ready",
            )
            return {
                "attachment": serialize_attachment_dto(att),
                "rejected": False,
                "error_detail": "",
                "group_photo_updated": False,
                "group_id": str(att.group_id) if att.group_id else None,
                "conversation_id": (
                    str(att.direct_conversation_id) if att.direct_conversation_id else None
                ),
            }

        needs_full_download = att.media_category in {
            MediaAttachment.Category.IMAGE,
            MediaAttachment.Category.GROUP_PHOTO,
        } or att.file_extension in {"docx", "xlsx", "pptx", "txt", "csv"}

        try:
            if needs_full_download:
                raw_bytes = gateway.download_bytes(
                    bucket=att.bucket_name,
                    key=att.storage_object_key,
                    max_bytes=min(max_allowed, _FULL_INSPECT_MAX_BYTES),
                )
                processed = validate_and_process_uploaded_bytes(
                    category=att.media_category,
                    extension=att.file_extension,
                    raw_bytes=raw_bytes,
                    reported_size=obj_info.size_bytes,
                    prefix_only=False,
                )
            else:
                head_bytes = gateway.download_prefix_bytes(
                    bucket=att.bucket_name,
                    key=att.storage_object_key,
                    max_bytes=_PREFIX_INSPECT_BYTES,
                )
                processed = validate_and_process_uploaded_bytes(
                    category=att.media_category,
                    extension=att.file_extension,
                    raw_bytes=head_bytes,
                    reported_size=obj_info.size_bytes,
                    prefix_only=True,
                )
        except (ValidationError, StorageError) as exc:
            att.status = MediaAttachment.Status.REJECTED
            att.failure_reason = (
                exc.message if isinstance(exc, ValidationError) else "Media verification failed."
            )[:250]
            att.save(update_fields=["status", "failure_reason", "updated_at"])
            _cleanup_storage_blobs(att)
            if isinstance(exc, StorageUnavailableError):
                raise
            return _rejected_result(att.failure_reason)

        if processed.sanitized_bytes is not None:
            gateway.upload_bytes(
                bucket=att.bucket_name,
                key=att.storage_object_key,
                data=processed.sanitized_bytes,
                content_type=processed.detected_mime_type,
            )

        thumb_key: str | None = None
        thumb_bucket = ""
        if processed.thumbnail_bytes is not None:
            thumb_bucket = att.bucket_name
            thumb_key = _build_opaque_thumb_key(target_type=att.target_type)
            gateway.upload_bytes(
                bucket=thumb_bucket,
                key=thumb_key,
                data=processed.thumbnail_bytes,
                content_type="image/webp",
            )

        att.detected_mime_type = processed.detected_mime_type
        att.actual_size_bytes = processed.actual_size_bytes
        att.sha256_hex = processed.sha256_hex
        att.width = processed.width
        att.height = processed.height
        att.exif_stripped = processed.exif_stripped
        att.thumbnail_bucket = thumb_bucket
        att.thumbnail_object_key = thumb_key

        verdict = evaluate_media_scan(att)
        att.scan_status = verdict.scan_status
        att.status = verdict.attachment_status
        att.failure_reason = verdict.detail[:250]
        if verdict.attachment_status == MediaAttachment.Status.READY:
            att.ready_at = now
        att.save()

        if verdict.attachment_status in {
            MediaAttachment.Status.REJECTED,
            MediaAttachment.Status.FAILED,
        }:
            _cleanup_storage_blobs(att)
            return _rejected_result(
                verdict.detail or "Uploaded file failed security verification."
            )

        group_photo_updated = False
        if (
            att.status == MediaAttachment.Status.READY
            and att.target_type == MediaAttachment.TargetType.GROUP_PHOTO
            and att.group_id is not None
        ):
            grp = GroupConversation.objects.select_for_update().get(id=att.group_id)
            old_photo = grp.photo_attachment
            grp.photo_attachment = att
            grp.photo_updated_at = now
            grp.save(update_fields=["photo_attachment", "photo_updated_at", "updated_at"])
            if old_photo is not None and old_photo.id != att.id:
                old_photo.status = MediaAttachment.Status.DELETED
                old_photo.deleted_at = now
                old_photo.save(update_fields=["status", "deleted_at", "updated_at"])
                _cleanup_storage_blobs(old_photo)
            GroupMembershipAuditEvent.objects.create(
                group=grp,
                actor_auth_user_id=actor_auth_user_id,
                event_type="photo_updated",
            )
            group_photo_updated = True

    record_audit_event(
        actor_auth_user_id=actor_auth_user_id,
        event_type="media.upload_completed",
        event_reference=f"{str(att.id)[:12]}:{att.status}",
    )
    return {
        "attachment": serialize_attachment_dto(att),
        "rejected": False,
        "error_detail": "",
        "group_photo_updated": group_photo_updated,
        "group_id": str(att.group_id) if att.group_id else None,
        "conversation_id": str(att.direct_conversation_id) if att.direct_conversation_id else None,
    }


def cancel_or_delete_upload_session(
    *,
    attachment_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Delete an unattached media upload before message send and purge storage object."""
    with transaction.atomic():
        att = MediaAttachment.objects.select_for_update().filter(id=attachment_id).first()
        if att is None or att.uploader_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Media attachment not found or access denied.")
        if att.direct_message_id is not None or att.group_message_id is not None:
            raise ValidationError(
                "Attached message media cannot be removed via upload cancellation; "
                "delete the message instead."
            )
        if att.target_type == MediaAttachment.TargetType.GROUP_PHOTO:
            GroupConversation.objects.filter(photo_attachment=att).update(
                photo_attachment=None, photo_updated_at=timezone.now()
            )
        att.status = MediaAttachment.Status.DELETED
        att.deleted_at = timezone.now()
        att.save(update_fields=["status", "deleted_at", "updated_at"])
        _cleanup_storage_blobs(att)

    return {"deleted": True, "id": str(attachment_id)}


def attach_ready_media_to_direct_message(
    *,
    attachment_ids: list[uuid.UUID],
    conversation: DirectConversation,
    sender_auth_user_id: uuid.UUID,
    message_id: uuid.UUID,
) -> list[MediaAttachment]:
    """Verify & bind READY unattached media attachments to a newly persisted 1:1 message."""
    unique_ids = list(dict.fromkeys(attachment_ids))
    max_per_msg = int(getattr(settings, "MEDIA_MAX_ATTACHMENTS_PER_MESSAGE", 10))
    if len(unique_ids) > max_per_msg:
        raise ValidationError(f"At most {max_per_msg} attachments can be sent in one message.")

    rows = list(
        MediaAttachment.objects.select_for_update().filter(id__in=unique_ids).order_by("created_at")
    )
    by_id = {r.id: r for r in rows}
    if len(by_id) != len(unique_ids):
        raise ValidationError("One or more referenced attachments were not found.")

    bound: list[MediaAttachment] = []
    for aid in unique_ids:
        att = by_id[aid]
        if att.uploader_auth_user_id != sender_auth_user_id:
            raise PermissionDenied("You do not own the referenced media attachment.")
        if (
            att.target_type != MediaAttachment.TargetType.DIRECT_CONVERSATION
            or att.direct_conversation_id != conversation.id
        ):
            raise PermissionDenied("Attachment does not belong to this conversation.")
        if att.direct_message_id is not None or att.group_message_id is not None:
            raise ValidationError("Attachment is already linked to another message.")
        if att.status != MediaAttachment.Status.READY:
            raise ValidationError(
                "All attachments must complete upload and validation before sending."
            )
        if (
            getattr(conversation, "e2ee_enabled", False)
            and att.encryption_scheme != MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
        ):
            raise ValidationError(
                "Plaintext media attachments are prohibited once E2EE is enabled."
            )
        att.direct_message_id = message_id
        att.save(update_fields=["direct_message", "updated_at"])
        bound.append(att)
    return bound


def attach_ready_media_to_group_message(
    *,
    attachment_ids: list[uuid.UUID],
    group: GroupConversation,
    sender_auth_user_id: uuid.UUID,
    message_id: uuid.UUID,
) -> list[MediaAttachment]:
    """Verify & bind READY unattached media attachments to a newly persisted group message."""
    unique_ids = list(dict.fromkeys(attachment_ids))
    max_per_msg = int(getattr(settings, "MEDIA_MAX_ATTACHMENTS_PER_MESSAGE", 10))
    if len(unique_ids) > max_per_msg:
        raise ValidationError(f"At most {max_per_msg} attachments can be sent in one message.")

    rows = list(
        MediaAttachment.objects.select_for_update().filter(id__in=unique_ids).order_by("created_at")
    )
    by_id = {r.id: r for r in rows}
    if len(by_id) != len(unique_ids):
        raise ValidationError("One or more referenced attachments were not found.")

    bound: list[MediaAttachment] = []
    for aid in unique_ids:
        att = by_id[aid]
        if att.uploader_auth_user_id != sender_auth_user_id:
            raise PermissionDenied("You do not own the referenced media attachment.")
        if att.target_type != MediaAttachment.TargetType.GROUP or att.group_id != group.id:
            raise PermissionDenied("Attachment does not belong to this group.")
        if att.direct_message_id is not None or att.group_message_id is not None:
            raise ValidationError("Attachment is already linked to another message.")
        if att.status != MediaAttachment.Status.READY:
            raise ValidationError(
                "All attachments must complete upload and validation before sending."
            )
        if (
            getattr(group, "e2ee_enabled", False)
            and att.encryption_scheme != MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
        ):
            raise ValidationError(
                "Plaintext media attachments are prohibited once E2EE is enabled."
            )
        att.group_message_id = message_id
        att.key_epoch = group.current_key_epoch
        att.save(update_fields=["group_message", "key_epoch", "updated_at"])
        bound.append(att)
    return bound


def clone_attachments_for_forward(
    *,
    source_attachments: list[MediaAttachment],
    target_conversation: DirectConversation,
    forwarder_auth_user_id: uuid.UUID,
    new_message_id: uuid.UUID,
) -> list[MediaAttachment]:
    """Create isolated copies in private storage for forwarded direct messages."""
    if not source_attachments:
        return []
    gateway = get_storage_gateway()
    cloned: list[MediaAttachment] = []
    now = timezone.now()
    for src in source_attachments:
        if src.status != MediaAttachment.Status.READY:
            continue
        if src.encryption_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM:
            raise PermissionDenied(
                "Encrypted attachments must be re-encrypted and uploaded by the forwarding client."
            )
        new_key = _build_opaque_object_key(
            target_type=MediaAttachment.TargetType.DIRECT_CONVERSATION,
            extension=src.file_extension,
        )
        gateway.copy_object(
            bucket=src.bucket_name,
            source_key=src.storage_object_key,
            destination_key=new_key,
        )
        new_thumb_key: str | None = None
        if src.thumbnail_object_key:
            new_thumb_key = _build_opaque_thumb_key(
                target_type=MediaAttachment.TargetType.DIRECT_CONVERSATION
            )
            gateway.copy_object(
                bucket=src.thumbnail_bucket or src.bucket_name,
                source_key=src.thumbnail_object_key,
                destination_key=new_thumb_key,
            )
        cloned.append(
            MediaAttachment.objects.create(
                uploader_auth_user_id=forwarder_auth_user_id,
                target_type=MediaAttachment.TargetType.DIRECT_CONVERSATION,
                direct_conversation=target_conversation,
                direct_message_id=new_message_id,
                client_upload_id=f"fwd:{uuid.uuid4()}",
                bucket_name=src.bucket_name,
                storage_object_key=new_key,
                thumbnail_bucket=src.thumbnail_bucket if new_thumb_key else "",
                thumbnail_object_key=new_thumb_key,
                media_category=src.media_category,
                original_filename=src.original_filename,
                file_extension=src.file_extension,
                declared_mime_type=src.declared_mime_type,
                detected_mime_type=src.detected_mime_type,
                declared_size_bytes=src.declared_size_bytes,
                actual_size_bytes=src.actual_size_bytes,
                sha256_hex=src.sha256_hex,
                width=src.width,
                height=src.height,
                duration_ms=src.duration_ms,
                status=MediaAttachment.Status.READY,
                scan_status=src.scan_status,
                exif_stripped=src.exif_stripped,
                encryption_scheme=src.encryption_scheme,
                upload_expires_at=now,
                uploaded_at=now,
                ready_at=now,
            )
        )
    return cloned


def soft_delete_message_attachments(
    *,
    direct_message_id: uuid.UUID | None = None,
    group_message_id: uuid.UUID | None = None,
) -> list[str]:
    """Revoke attachment records when their owning message is deleted for everyone."""
    qs = MediaAttachment.objects.all()
    if direct_message_id is not None:
        qs = qs.filter(direct_message_id=direct_message_id)
    elif group_message_id is not None:
        qs = qs.filter(group_message_id=group_message_id)
    else:
        return []

    now = timezone.now()
    deleted_ids: list[str] = []
    for att in qs.exclude(status=MediaAttachment.Status.DELETED):
        att.status = MediaAttachment.Status.DELETED
        att.deleted_at = now
        att.save(update_fields=["status", "deleted_at", "updated_at"])
        _cleanup_storage_blobs(att)
        deleted_ids.append(str(att.id))
    return deleted_ids


def authorize_media_download(
    *,
    attachment_id: uuid.UUID,
    requester_auth_user_id: uuid.UUID,
    variant: str = "original",
    force_download: bool = False,
) -> dict[str, Any]:
    """Verify active membership, message visibility, scan gate & mint short-lived signed URL."""
    _require_active_profile(requester_auth_user_id)

    att = (
        MediaAttachment.objects.select_related(
            "direct_conversation",
            "direct_message",
            "group",
            "group_message",
        )
        .filter(id=attachment_id)
        .first()
    )
    if att is None or att.status == MediaAttachment.Status.DELETED:
        raise PermissionDenied("Attachment not found or access denied.")

    is_e2ee_blob = att.encryption_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
    require_scan = bool(getattr(settings, "MEDIA_REQUIRE_MALWARE_SCAN", False))
    scan_ok = (
        att.scan_status == MediaAttachment.ScanStatus.CLEAN
        or is_e2ee_blob
        or (att.scan_status == MediaAttachment.ScanStatus.SKIPPED_NO_SCANNER and not require_scan)
    )
    if att.status != MediaAttachment.Status.READY or not scan_ok:
        raise PermissionDenied("Attachment is not cleared for download.")

    if att.direct_message_id is not None and att.direct_message is not None:
        conv = att.direct_conversation
        if conv is None:
            raise PermissionDenied("Conversation unavailable.")
        if requester_auth_user_id not in {
            conv.participant_low_auth_id,
            conv.participant_high_auth_id,
        }:
            raise PermissionDenied("You are not authorized to access this conversation attachment.")
        if att.direct_message.deleted_for_everyone_at is not None:
            raise PermissionDenied("Attachment was removed.")
        if MessageUserHide.objects.filter(
            message_id=att.direct_message_id, user_auth_user_id=requester_auth_user_id
        ).exists():
            raise PermissionDenied("Attachment is unavailable.")
    elif att.group_message_id is not None and att.group_message is not None:
        if att.group is None or att.group.is_deleted:
            raise PermissionDenied("Group unavailable.")
        gp = GroupParticipant.objects.filter(
            group_id=att.group_id,
            user_auth_user_id=requester_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).first()
        if gp is None or att.group_message.seq_num <= gp.min_visible_seq:
            raise PermissionDenied("Active group membership required to access this attachment.")
        if att.group_message.deleted_for_everyone_at is not None:
            raise PermissionDenied("Attachment was removed.")
        if GroupMessageUserHide.objects.filter(
            message_id=att.group_message_id, user_auth_user_id=requester_auth_user_id
        ).exists():
            raise PermissionDenied("Attachment is unavailable.")
    elif att.target_type == MediaAttachment.TargetType.GROUP_PHOTO and att.group is not None:
        if att.group.is_deleted or att.group.photo_attachment_id != att.id:
            raise PermissionDenied("Group photo is unavailable.")
        is_active_member = GroupParticipant.objects.filter(
            group_id=att.group_id,
            user_auth_user_id=requester_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).exists()
        if not is_active_member:
            raise PermissionDenied("Active group membership required to access group photo.")
    else:
        # Unattached staged draft: uploader only!
        if att.uploader_auth_user_id != requester_auth_user_id:
            raise PermissionDenied("Access denied.")

    clean_variant = (
        "thumbnail" if (variant == "thumbnail" and att.thumbnail_object_key) else "original"
    )
    disposition = get_download_disposition(att.media_category, force_download=force_download)
    ttl = int(getattr(settings, "MEDIA_SIGNED_DOWNLOAD_TTL_SECONDS", 120))
    now = timezone.now()

    bucket = (
        att.thumbnail_bucket or att.bucket_name if clean_variant == "thumbnail" else att.bucket_name
    )
    key = att.thumbnail_object_key if clean_variant == "thumbnail" else att.storage_object_key
    if not key:
        raise PermissionDenied("Media object key unavailable.")

    gateway = get_storage_gateway()
    signed_url = gateway.create_signed_download_url(
        bucket=bucket,
        key=key,
        expires_in=ttl,
        download_filename=(
            None
            if (is_e2ee_blob or disposition != "attachment")
            else att.original_filename
        ),
    )

    thumb_mime = "application/octet-stream" if is_e2ee_blob else "image/webp"
    return {
        "attachment_id": str(att.id),
        "url": signed_url,
        "expires_in": ttl,
        "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
        "variant": clean_variant,
        "content_disposition": disposition,
        "filename": "encrypted.bin" if is_e2ee_blob else att.original_filename,
        "mime_type": thumb_mime
        if clean_variant == "thumbnail"
        else (att.detected_mime_type or att.declared_mime_type),
        "size_bytes": att.actual_size_bytes or att.declared_size_bytes,
        "encryption_scheme": att.encryption_scheme,
        "client_crypto_header": att.client_crypto_header,
    }


def authorize_group_photo_download(
    *,
    group_id: uuid.UUID,
    requester_auth_user_id: uuid.UUID,
    variant: str = "thumbnail",
) -> dict[str, Any]:
    group = GroupConversation.objects.filter(id=group_id, is_deleted=False).first()
    if group is None:
        raise PermissionDenied("Group not found or access denied.")
    is_member = GroupParticipant.objects.filter(
        group=group,
        user_auth_user_id=requester_auth_user_id,
        status=GroupParticipant.Status.ACTIVE,
    ).exists()
    if not is_member:
        raise PermissionDenied("Active group membership is required.")
    if group.photo_attachment_id is None:
        raise ValidationError("This group does not currently have a photo.")
    return authorize_media_download(
        attachment_id=group.photo_attachment_id,
        requester_auth_user_id=requester_auth_user_id,
        variant=variant,
    )


def remove_group_photo(*, group_id: uuid.UUID, actor_auth_user_id: uuid.UUID) -> dict[str, Any]:
    with transaction.atomic():
        group = (
            GroupConversation.objects.select_for_update()
            .filter(id=group_id, is_deleted=False)
            .first()
        )
        if group is None:
            raise PermissionDenied("Group not found or access denied.")
        gp = GroupParticipant.objects.filter(
            group=group,
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).first()
        if gp is None:
            raise PermissionDenied("Active group membership required.")
        if (
            group.who_can_edit_info != GroupConversation.PermissionScope.ALL_MEMBERS
            and gp.role != GroupParticipant.Role.ADMIN
        ):
            raise PermissionDenied("Only group administrators may remove the group photo.")

        old_photo = group.photo_attachment
        if old_photo is not None:
            now = timezone.now()
            group.photo_attachment = None
            group.photo_updated_at = now
            group.save(update_fields=["photo_attachment", "photo_updated_at", "updated_at"])
            old_photo.status = MediaAttachment.Status.DELETED
            old_photo.deleted_at = now
            old_photo.save(update_fields=["status", "deleted_at", "updated_at"])
            _cleanup_storage_blobs(old_photo)
            GroupMembershipAuditEvent.objects.create(
                group=group,
                actor_auth_user_id=actor_auth_user_id,
                event_type="photo_removed",
            )
    return {"removed": True, "group_id": str(group_id)}


def purge_expired_and_orphaned_media(*, older_than_minutes: int | None = None) -> dict[str, int]:
    """Expire stale uploads and remove orphaned unattached blobs safely."""
    minutes = (
        int(older_than_minutes)
        if older_than_minutes is not None
        else int(getattr(settings, "MEDIA_ORPHAN_EXPIRY_MINUTES", 60))
    )
    now = timezone.now()
    cutoff = now - timedelta(minutes=minutes)

    expired_count = 0
    orphan_count = 0

    with rls_elevated_scope("app.allow_media_cleanup"):
        stale_pending = list(
            MediaAttachment.objects.filter(
                status=MediaAttachment.Status.PENDING_UPLOAD,
                upload_expires_at__lt=now,
            )
        )
        for att in stale_pending:
            att.status = MediaAttachment.Status.EXPIRED
            att.failure_reason = "Upload session expired."
            att.save(update_fields=["status", "failure_reason", "updated_at"])
            _cleanup_storage_blobs(att)
            expired_count += 1

        orphans = list(
            MediaAttachment.objects.filter(
                direct_message__isnull=True,
                group_message__isnull=True,
                created_at__lt=cutoff,
            )
            .exclude(target_type=MediaAttachment.TargetType.GROUP_PHOTO)
            .exclude(status__in=[MediaAttachment.Status.DELETED, MediaAttachment.Status.EXPIRED])
            .filter(
                Q(status=MediaAttachment.Status.READY)
                | Q(status=MediaAttachment.Status.UPLOADED)
                | Q(status=MediaAttachment.Status.PENDING_SCAN)
                | Q(status=MediaAttachment.Status.FAILED)
                | Q(status=MediaAttachment.Status.REJECTED)
            )
        )
        for att in orphans:
            att.status = MediaAttachment.Status.DELETED
            att.deleted_at = now
            att.save(update_fields=["status", "deleted_at", "updated_at"])
            _cleanup_storage_blobs(att)
            orphan_count += 1

    return {"expired_pending": expired_count, "deleted_orphans": orphan_count}
