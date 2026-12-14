"""Server-signed, actor-bound HMAC capability tokens avoiding raw user ID exposure."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied


def derive_capability_signing_key(domain_label: str = "pmp-phase05-recipient-token") -> bytes:
    """Derive scoped 32-byte HMAC key from server secret outside the database."""
    raw_secret: Any = getattr(settings, "PHONE_HMAC_SECRET", b"") or getattr(
        settings, "SECRET_KEY", ""
    )
    if isinstance(raw_secret, str):
        raw_secret = raw_secret.encode("utf-8")
    if not raw_secret or len(raw_secret) < 16:
        raise ImproperlyConfigured("Server signing secret is not sufficiently configured.")
    return hashlib.sha256(f"{domain_label}:".encode("ascii") + bytes(raw_secret)).digest()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + padding)


def sign_capability_token(
    *,
    purpose: str,
    actor_auth_user_id: uuid.UUID,
    target_auth_user_id: uuid.UUID,
    ttl_seconds: int,
    domain_label: str = "pmp-phase05-recipient-token",
) -> str:
    """Mint an expiring, actor-bound opaque capability token."""
    payload_bytes = json.dumps(
        {
            "v": 1,
            "purpose": purpose,
            "actor": str(actor_auth_user_id),
            "recipient": str(target_auth_user_id),
            "exp": int(time.time()) + max(30, int(ttl_seconds)),
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    sig = hmac.new(
        derive_capability_signing_key(domain_label), payload_bytes, hashlib.sha256
    ).digest()
    return f"{_b64url_encode(payload_bytes)}.{_b64url_encode(sig)}"


def verify_capability_token(
    *,
    token: str,
    expected_purpose: str,
    actor_auth_user_id: uuid.UUID,
    domain_label: str = "pmp-phase05-recipient-token",
) -> uuid.UUID:
    """Verify signature, expiry, and actor binding; returns target user UUID."""
    raw = (token or "").strip()
    if "." not in raw or len(raw) > 1024:
        raise PermissionDenied("Invalid capability authorization reference.")

    payload_part, sig_part = raw.split(".", 1)
    try:
        payload_bytes = _b64url_decode(payload_part)
        provided_sig = _b64url_decode(sig_part)
    except ValueError as exc:
        raise PermissionDenied("Malformed capability authorization reference.") from exc

    expected_sig = hmac.new(
        derive_capability_signing_key(domain_label), payload_bytes, hashlib.sha256
    ).digest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise PermissionDenied("Capability authorization signature is invalid.")

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PermissionDenied("Malformed capability authorization payload.") from exc

    if (
        not isinstance(payload, dict)
        or payload.get("purpose") != expected_purpose
        or payload.get("actor") != str(actor_auth_user_id)
    ):
        raise PermissionDenied("Capability authorization is not bound to the caller.")

    exp = payload.get("exp")
    if not isinstance(exp, int) or exp < int(time.time()):
        raise PermissionDenied("Capability authorization reference has expired.")

    try:
        target_id = uuid.UUID(str(payload.get("recipient", "")))
    except ValueError as exc:
        raise PermissionDenied("Invalid target in capability authorization reference.") from exc

    if target_id == actor_auth_user_id:
        raise PermissionDenied("Capability target cannot match the caller.")

    return target_id
