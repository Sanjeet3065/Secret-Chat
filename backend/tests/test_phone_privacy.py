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
def test_supabase_jwt_phone_claim_without_plus_normalizes_and_invalid_rejects_401(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = str(uuid.uuid4())
    # Supabase GoTrue emits phone claims without a leading '+' (e.g. "919876543210")
    token = jwt_keys["mint_token"](sub=user_id, phone="919876543210", session_id=str(uuid.uuid4()))
    resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert resp.status_code == 200
    mapping = PrivateIdentityMapping.objects.get(auth_user_id=uuid.UUID(user_id))
    assert verify_phone_hmac("+919876543210", mapping.phone_hmac) is True

    bad_token = jwt_keys["mint_token"](
        sub=str(uuid.uuid4()), phone="not-a-phone", session_id=str(uuid.uuid4())
    )
    bad_resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {bad_token}")
    assert bad_resp.status_code == 401


@pytest.mark.django_db
def test_suspended_phone_hmac_blocks_reregistration_and_orphaned_reclaims(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    from apps.accounts.services import upsert_private_identity_mapping
    from apps.profiles.models import UserProfile

    phone_hmac = compute_phone_hmac("+919876543299")
    suspended_uid = uuid.uuid4()
    UserProfile.objects.create(
        auth_user_id=suspended_uid,
        display_name="Suspended Member",
        account_status=UserProfile.AccountStatus.SUSPENDED,
    )
    upsert_private_identity_mapping(auth_user_id=suspended_uid, phone_hmac=phone_hmac)

    blocked_token = jwt_keys["mint_token"](
        sub=str(uuid.uuid4()), phone="919876543299", session_id=str(uuid.uuid4())
    )
    blocked_resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {blocked_token}")
    assert blocked_resp.status_code == 403

    # Orphaned mapping (previous profile deleted) can be safely reclaimed by new verified user.
    orphan_hmac = compute_phone_hmac("+919876543288")
    orphan_old_uid = uuid.uuid4()
    upsert_private_identity_mapping(auth_user_id=orphan_old_uid, phone_hmac=orphan_hmac)
    new_uid = str(uuid.uuid4())
    ok_token = jwt_keys["mint_token"](
        sub=new_uid, phone="919876543288", session_id=str(uuid.uuid4())
    )
    ok_resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {ok_token}")
    assert ok_resp.status_code == 200
    reclaimed = PrivateIdentityMapping.objects.get(auth_user_id=uuid.UUID(new_uid))
    assert reclaimed.phone_hmac == orphan_hmac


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
