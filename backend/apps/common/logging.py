"""Structured logging with automatic PII, secret, phone, and token redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

_JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}")
_PHONE_E164_PATTERN = re.compile(r"(?<![\w.])\+[1-9]\d{6,14}\b")
_LIVEKIT_ROOM_PATTERN = re.compile(r"\bpmp-c-[A-Za-z0-9_-]{8,}\b")
_SENSITIVE_KV_PATTERN = re.compile(
    r"(?i)\b(phone|phone_hmac|otp|password|access_token|refresh_token|ticket|secret|authorization|apikey|service_role_key|livekit_api_key|livekit_api_secret|room_token|livekit_token|livekit_room_name|livekit_identity|ciphertext_b64|signing_public_key_b64|identity_public_key_b64|proof_signature_b64|key_package_b64|commit_b64|welcome_b64|ratchet_tree_b64|cek_b64|private_key|call_media_key)\b"
    r"(\s*[:=]\s*)([\"']?)([^\s,\"'}{]+)(\3)"
)
_SIGNED_URL_TOKEN_PATTERN = re.compile(r"([?&](?:token|apikey)=)[^&\s\"']+", re.IGNORECASE)


def scrub_sensitive_text(value: str) -> str:
    """Remove JWTs, Bearer tokens, LiveKit rooms, signed-URL params, phones, and secrets."""
    scrubbed = _JWT_PATTERN.sub("[REDACTED_JWT]", value)
    scrubbed = _BEARER_PATTERN.sub("Bearer [REDACTED_TOKEN]", scrubbed)
    scrubbed = _PHONE_E164_PATTERN.sub("[REDACTED_PHONE]", scrubbed)
    scrubbed = _LIVEKIT_ROOM_PATTERN.sub("[REDACTED_ROOM]", scrubbed)
    scrubbed = _SIGNED_URL_TOKEN_PATTERN.sub(r"\1[REDACTED]", scrubbed)
    return _SENSITIVE_KV_PATTERN.sub(r"\1\2\3[REDACTED]\5", scrubbed)


class PiiRedactingFilter(logging.Filter):
    """Logging filter that strips sensitive authentication and phone data before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = scrub_sensitive_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (
                        "[REDACTED]"
                        if str(k).lower()
                        in {
                            "phone",
                            "otp",
                            "password",
                            "token",
                            "ticket",
                            "room_token",
                            "livekit_token",
                            "livekit_room_name",
                            "livekit_identity",
                            "livekit_api_key",
                            "livekit_api_secret",
                            "ciphertext_b64",
                            "private_key",
                            "cek_b64",
                            "call_media_key",
                            "welcome_b64",
                            "commit_b64",
                        }
                        else scrub_sensitive_text(str(v))
                    )
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    scrub_sensitive_text(str(arg)) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Compact structured JSON log formatter guaranteed free of raw secrets."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_sensitive_text(record.getMessage()),
        }
        event_ref = getattr(record, "event_reference", None)
        if event_ref:
            payload["event_reference"] = scrub_sensitive_text(str(event_ref))
        return json.dumps(payload, separators=(",", ":"))
