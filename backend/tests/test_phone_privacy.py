"""Private phone-number protection across HMAC, APIs, AuditEvents, and log scrubbing."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.models import AuditEvent, PrivateIdentityMapping
from apps.accounts.services import (
    compute_phone_hmac,
    record_audit_event,
    verify_phone_hmac,
)
from apps.common.logging import PiiRedactingFilter, StructuredJsonFormatter, scrub_sensitive_text

E164_REGEX = re.compile(r"\+[1-9]\d{6,14}")


def test_phone_hmac_uses_keyed_hmac_and_constant_time_verify() -> None:
    raw_phone = "+1 (415) 555-2671"
    digest = compute_phone_hmac(raw_phone)
    unsalted_sha256 = hashlib.sha256(b"+14155552671").digest()

    assert len(digest) == 32
    assert digest != unsalted_sha256
    assert verify_phone_hmac("+14155552671", digest) is True
    assert verify_phone_hmac("+14155552672", digest) is False

    with pytest.raises(ValidationError):
        compute_phone_hmac("not-a-phone")


@pytest.mark.django_db
def test_ordinary_apis_never_expose_raw_phone_hmac_or_phone_directory(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    # No public phone directory exists; private /api/v1/contacts/ requires auth (401)
    assert api_client.get("/api/v1/users/search/").status_code == 404
    assert api_client.get("/api/v1/directory/").status_code == 404
    assert api_client.get("/api/v1/contacts/").status_code == 401

    user_id = str(uuid.uuid4())
    raw_phone = "+14155552671"
    token = jwt_keys["mint_token"](sub=user_id, phone=raw_phone, session_id=str(uuid.uuid4()))

    for path in (
        "/api/v1/health/",
        "/api/v1/me/",
        "/api/v1/me/status/",
        "/api/v1/me/privacy/",
        "/api/v1/me/devices/",
        "/api/v1/me/sessions/",
    ):
        resp = api_client.get(path, HTTP_AUTHORIZATION=f"Bearer {token}")
        assert resp.status_code == 200
        serialized = json.dumps(resp.json())
        assert raw_phone not in serialized
        assert not E164_REGEX.search(serialized)
        assert "phone_hmac" not in serialized
        assert "phone" not in serialized

    # Verify PrivateIdentityMapping stored HMAC silently behind backend boundary
    mapping = PrivateIdentityMapping.objects.get(auth_user_id=uuid.UUID(user_id))
    assert verify_phone_hmac(raw_phone, mapping.phone_hmac) is True


@pytest.mark.django_db
def test_audit_events_and_log_scrubber_redact_phones_jwts_otps_and_tickets() -> None:
    actor_id = uuid.uuid4()
    ev = record_audit_event(
        actor_auth_user_id=actor_id,
        event_type="security.check",
        event_reference="attempt for +14155552671 otp=994422",
    )
    assert isinstance(ev, AuditEvent)
    assert "+14155552671" not in ev.event_reference
    assert "994422" not in ev.event_reference

    fake_jwt = "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart123"
    dirty_log = (
        f"Auth header Bearer {fake_jwt} failed for phone=+14155552671 "
        "password=SuperSecret99 ticket=tok12345"
    )
    clean_text = scrub_sensitive_text(dirty_log)
    assert fake_jwt not in clean_text
    assert "+14155552671" not in clean_text
    assert "SuperSecret99" not in clean_text
    assert "tok12345" not in clean_text

    record = logging.LogRecord(
        name="apps.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed login for +14155552671 bearer %s",
        args=(f"Bearer {fake_jwt}",),
        exc_info=None,
    )
    PiiRedactingFilter().filter(record)
    formatted = StructuredJsonFormatter().format(record)
    assert "+14155552671" not in formatted
    assert fake_jwt not in formatted
