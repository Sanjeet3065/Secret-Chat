"""Server-side keyed HMAC phone protection, constant-time compare, and safe provisioning."""

from __future__ import annotations

import hashlib
import hmac
import re
import uuid
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.db import IntegrityError, connection, models, transaction
from django.utils import timezone

from apps.accounts.models import AuditEvent, PrivateIdentityMapping
from apps.common.db_context import set_rls_user_context
from apps.common.logging import scrub_sensitive_text

_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def _get_or_create_race_safe[ModelT: models.Model](
    model: type[ModelT],
    *,
    defaults: dict[str, Any] | None = None,
    **lookup: Any,
) -> tuple[ModelT, bool]:
    """
    Execute get_or_create inside a nested savepoint so concurrent unique-key races
    recover cleanly without leaving the enclosing transaction in an aborted state.
    """
    try:
        with transaction.atomic():
            return model.objects.get_or_create(defaults=defaults, **lookup)
    except IntegrityError:
        existing = model.objects.filter(**lookup).first()
        if existing is None:
            raise
        return existing, False


def normalize_e164_phone(raw_phone: str) -> str:
    """Normalize and validate strict E.164 phone format."""
    cleaned = re.sub(r"[\s\-().]", "", (raw_phone or "").strip())
    if not _E164_RE.match(cleaned):
        raise ValidationError("Phone number must be valid E.164 format.")
    return cleaned


def compute_phone_hmac(raw_e164_phone: str) -> bytes:
    """Compute keyed HMAC-SHA256 digest using out-of-database server pepper."""
    secret = getattr(settings, "PHONE_HMAC_SECRET", b"")
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if not secret or len(secret) < 16:
        raise ImproperlyConfigured("PHONE_HMAC_SECRET must be configured with >= 16 bytes.")

    normalized = normalize_e164_phone(raw_e164_phone)
    return hmac.new(secret, normalized.encode("utf-8"), hashlib.sha256).digest()


def verify_phone_hmac(raw_e164_phone: str, stored_hmac: bytes | memoryview) -> bool:
    """Verify phone number against stored HMAC using constant-time comparison."""
    expected = compute_phone_hmac(raw_e164_phone)
    return hmac.compare_digest(expected, bytes(stored_hmac))


def sanitize_event_reference(raw_ref: str) -> str:
    """Ensure audit event_reference never carries PII, raw phone numbers, or tokens."""
    scrubbed = scrub_sensitive_text((raw_ref or "").strip())
    if not scrubbed:
        return "system"
    return scrubbed[:64]


def record_audit_event(
    *,
    actor_auth_user_id: uuid.UUID,
    event_type: str,
    event_reference: str,
) -> AuditEvent:
    """Persist strictly non-PII security event row."""
    clean_type = sanitize_event_reference(event_type)[:64]
    clean_ref = sanitize_event_reference(event_reference)
    return AuditEvent.objects.create(
        actor_auth_user_id=actor_auth_user_id,
        event_type=clean_type,
        event_reference=clean_ref,
    )


def upsert_private_identity_mapping(
    *,
    auth_user_id: uuid.UUID,
    phone_hmac: bytes,
) -> PrivateIdentityMapping:
    """Create or rotate keyed phone HMAC mapping inside elevated transaction-local RLS context."""
    set_rls_user_context(auth_user_id, allow_identity_mapping=True)
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.upsert_private_identity_mapping_safe(%s::uuid, %s::bytea);",
                [str(auth_user_id), bytes(phone_hmac)],
            )
            outcome_row = cursor.fetchone()
        outcome = outcome_row[0] if outcome_row else "denied"
        if outcome == "suspended":
            raise PermissionDenied("Account access is not permitted.")
        if outcome in {"conflict", "denied"}:
            raise PermissionDenied("Account identity mapping conflict.")
        return PrivateIdentityMapping.objects.get(auth_user_id=auth_user_id)

    try:
        mapping, created = _get_or_create_race_safe(
            PrivateIdentityMapping,
            auth_user_id=auth_user_id,
            defaults={"phone_hmac": phone_hmac},
        )
    except IntegrityError as exc:
        from apps.profiles.models import UserProfile

        with transaction.atomic():
            conflicting = PrivateIdentityMapping.objects.filter(
                phone_hmac=phone_hmac
            ).first()
            if conflicting is not None and conflicting.auth_user_id != auth_user_id:
                if UserProfile.objects.filter(
                    auth_user_id=conflicting.auth_user_id,
                    account_status=UserProfile.AccountStatus.SUSPENDED,
                ).exists():
                    raise PermissionDenied("Account access is not permitted.") from exc
                if UserProfile.objects.filter(auth_user_id=conflicting.auth_user_id).exists():
                    raise PermissionDenied("Account identity mapping conflict.") from exc
                conflicting.delete()
            mapping, created = _get_or_create_race_safe(
                PrivateIdentityMapping,
                auth_user_id=auth_user_id,
                defaults={"phone_hmac": phone_hmac},
            )

    if not created and not hmac.compare_digest(bytes(mapping.phone_hmac), bytes(phone_hmac)):
        mapping.phone_hmac = phone_hmac
        mapping.save(update_fields=["phone_hmac", "updated_at"])
    return mapping


def ensure_user_records(
    *,
    auth_user_id: uuid.UUID,
    session_reference: str | None = None,
    jwt_phone_hmac: bytes | None = None,
    device_label: str | None = None,
    platform: str | None = None,
) -> tuple:
    """
    Idempotently bootstrap UserProfile, PrivacySettings, optional PrivateIdentityMapping,
    optional UserDevice, and optional UserSession inside the active atomic context.
    """
    from apps.devices.models import UserDevice
    from apps.privacy.models import PrivacySettings
    from apps.profiles.models import UserProfile
    from apps.sessions.models import UserSession

    profile, _created = _get_or_create_race_safe(
        UserProfile,
        auth_user_id=auth_user_id,
        defaults={"display_name": "Member"},
    )
    privacy_settings, _ = _get_or_create_race_safe(
        PrivacySettings,
        auth_user_id=auth_user_id,
    )

    if jwt_phone_hmac is not None:
        upsert_private_identity_mapping(
            auth_user_id=auth_user_id,
            phone_hmac=jwt_phone_hmac,
        )

    if session_reference:
        now = timezone.now()
        session, sess_created = _get_or_create_race_safe(
            UserSession,
            auth_user_id=auth_user_id,
            session_reference=session_reference,
            defaults={"last_active_at": now},
        )
        if not sess_created and session.revoked_at is None:
            session.last_active_at = now
            session.save(update_fields=["last_active_at"])

    if device_label:
        safe_label = sanitize_event_reference(device_label)[:64]
        safe_platform = platform if platform in {"web", "ios", "android"} else "web"
        now = timezone.now()
        device, dev_created = _get_or_create_race_safe(
            UserDevice,
            auth_user_id=auth_user_id,
            device_label=safe_label,
            platform=safe_platform,
            defaults={"last_active_at": now},
        )
        if not dev_created and device.revoked_at is None:
            device.last_active_at = now
            device.save(update_fields=["last_active_at"])

    return profile, privacy_settings
