"""Authenticated self-profile, account status, devices, and sessions API tests."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import AuditEvent, PrivateIdentityMapping
from apps.accounts.services import (
    compute_phone_hmac,
    ensure_user_records,
    upsert_private_identity_mapping,
)
from apps.devices.models import UserDevice
from apps.privacy.models import PrivacySettings
from apps.profiles.models import UserProfile


@pytest.mark.django_db
def test_profile_requires_authentication(api_client: object) -> None:
    assert api_client.get("/api/v1/me/").status_code == 401
    patch_resp = api_client.patch("/api/v1/me/", {"display_name": "Test"}, format="json")
    assert patch_resp.status_code == 401
    assert api_client.get("/api/v1/me/status/").status_code == 401
    assert api_client.get("/api/v1/me/devices/").status_code == 401
    assert api_client.get("/api/v1/me/sessions/").status_code == 401


@pytest.mark.django_db
def test_profile_get_and_display_name_update(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    token = jwt_keys["mint_token"](sub=user_id, session_id=session_id)

    get_resp = api_client.get(
        "/api/v1/me/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_CLIENT_DEVICE="Firefox on Linux",
        HTTP_X_CLIENT_PLATFORM="web",
    )
    assert get_resp.status_code == 200
    profile_data = get_resp.json()
    assert profile_data["display_name"] == "Member"
    assert profile_data["account_status"] == "active"
    assert "id" not in profile_data
    assert "auth_user_id" not in profile_data

    patch_resp = api_client.patch(
        "/api/v1/me/",
        {"display_name": "  Meera Patel  "},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["display_name"] == "Meera Patel"
    assert AuditEvent.objects.filter(
        actor_auth_user_id=uuid.UUID(user_id),
        event_type="profile.updated",
    ).exists()

    # Check status, devices, and sessions endpoints
    status_resp = api_client.get("/api/v1/me/status/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert status_resp.status_code == 200
    assert status_resp.json()["account_status"] == "active"
    assert status_resp.json()["profile_initialized"] is True

    dev_resp = api_client.get("/api/v1/me/devices/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert dev_resp.status_code == 200
    assert dev_resp.json()["results"][0]["device_label"] == "Firefox on Linux"

    sess_resp = api_client.get("/api/v1/me/sessions/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert sess_resp.status_code == 200
    sess_item = sess_resp.json()["results"][0]
    assert sess_item["is_current"] is True
    assert "session_reference" not in sess_item
    assert "access_token" not in sess_item


@pytest.mark.django_db
def test_invalid_display_names_rejected(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    token = jwt_keys["mint_token"](sub=str(uuid.uuid4()))

    for bad_name in ("", "   ", "a" * 65, "@handle", "+14155552671"):
        resp = api_client.patch(
            "/api/v1/me/",
            {"display_name": bad_name},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        assert resp.status_code == 400

    # Extra unknown field rejected
    extra = api_client.patch(
        "/api/v1/me/",
        {"display_name": "Valid Name", "account_status": "suspended"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert extra.status_code == 400


@pytest.mark.django_db
def test_cross_user_isolation_and_suspended_block(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    tok_a = jwt_keys["mint_token"](sub=user_a, session_id=str(uuid.uuid4()))
    tok_b = jwt_keys["mint_token"](sub=user_b, session_id=str(uuid.uuid4()))

    api_client.patch(
        "/api/v1/me/",
        {"display_name": "User A Private"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    api_client.patch(
        "/api/v1/me/",
        {"display_name": "User B Private"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    )

    me_a = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {tok_a}").json()
    me_b = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {tok_b}").json()
    sessions_b = api_client.get(
        "/api/v1/me/sessions/", HTTP_AUTHORIZATION=f"Bearer {tok_b}"
    ).json()
    assert me_a["display_name"] == "User A Private"
    assert me_b["display_name"] == "User B Private"
    assert len(sessions_b["results"]) == 1

    # Suspended account cannot update display name
    UserProfile.objects.filter(auth_user_id=uuid.UUID(user_a)).update(
        account_status=UserProfile.AccountStatus.SUSPENDED
    )
    blocked = api_client.patch(
        "/api/v1/me/",
        {"display_name": "Should Fail"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert blocked.status_code == 403


@pytest.mark.django_db
def test_device_uniqueness_sequential_idempotency_and_soft_revocation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = uuid.uuid4()
    token = jwt_keys["mint_token"](sub=str(user_id), session_id=str(uuid.uuid4()))

    for _ in range(3):
        resp = api_client.get(
            "/api/v1/me/",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_CLIENT_DEVICE="Firefox on Linux",
            HTTP_X_CLIENT_PLATFORM="web",
        )
        assert resp.status_code == 200

    assert UserDevice.objects.filter(auth_user_id=user_id).count() == 1
    device = UserDevice.objects.get(auth_user_id=user_id)

    # DB constraint forbids duplicate (auth_user_id, device_label, platform) rows.
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            UserDevice.objects.create(
                auth_user_id=user_id,
                device_label="Firefox on Linux",
                platform="web",
            )

    # Soft-deactivation remains intact on repeat requests and does not spawn a duplicate row.
    frozen_revoked_at = timezone.now()
    frozen_last_active = device.last_active_at
    device.revoked_at = frozen_revoked_at
    device.save(update_fields=["revoked_at"])

    repeat_resp = api_client.get(
        "/api/v1/me/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_CLIENT_DEVICE="Firefox on Linux",
        HTTP_X_CLIENT_PLATFORM="web",
    )
    assert repeat_resp.status_code == 200
    assert UserDevice.objects.filter(auth_user_id=user_id).count() == 1
    refetched = UserDevice.objects.get(auth_user_id=user_id)
    assert refetched.revoked_at == frozen_revoked_at
    assert refetched.last_active_at == frozen_last_active


@pytest.mark.django_db
def test_concurrent_device_and_identity_mapping_race_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid.uuid4()
    initial_phone_hmac = compute_phone_hmac("+14155550199")

    # Pre-seed winning rows (as committed concurrently by a parallel request just before INSERT),
    # then force get_or_create to hit real SQLite/DB IntegrityError on INSERT inside savepoints.
    PrivateIdentityMapping.objects.create(auth_user_id=user_id, phone_hmac=initial_phone_hmac)
    UserDevice.objects.create(
        auth_user_id=user_id,
        device_label="Pixel Phone",
        platform="android",
    )

    def racing_mapping_get_or_create(defaults: dict | None = None, **lookup: object):
        row = PrivateIdentityMapping.objects.create(**lookup, **(defaults or {}))
        return row, True

    def racing_device_get_or_create(defaults: dict | None = None, **lookup: object):
        row = UserDevice.objects.create(**lookup, **(defaults or {}))
        return row, True

    monkeypatch.setattr(
        PrivateIdentityMapping.objects,
        "get_or_create",
        racing_mapping_get_or_create,
    )
    monkeypatch.setattr(UserDevice.objects, "get_or_create", racing_device_get_or_create)

    with transaction.atomic():
        profile, _privacy = ensure_user_records(
            auth_user_id=user_id,
            session_reference="race_sess_ref_1",
            jwt_phone_hmac=initial_phone_hmac,
            device_label="Pixel Phone",
            platform="android",
        )
        rotated = upsert_private_identity_mapping(
            auth_user_id=user_id,
            phone_hmac=compute_phone_hmac("+14155550200"),
        )

    assert profile.auth_user_id == user_id
    assert PrivateIdentityMapping.objects.filter(auth_user_id=user_id).count() == 1
    assert UserDevice.objects.filter(auth_user_id=user_id).count() == 1
    assert rotated.auth_user_id == user_id


@pytest.mark.django_db
def test_partial_provisioning_failure_rolls_back_cleanly_and_recovers(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid.uuid4()
    token = jwt_keys["mint_token"](
        sub=str(user_id),
        session_id=str(uuid.uuid4()),
        phone="+14155550155",
    )

    original_device_get_or_create = UserDevice.objects.get_or_create

    def boom_on_device(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("transient downstream failure after profile creation")

    monkeypatch.setattr(UserDevice.objects, "get_or_create", boom_on_device)

    err_resp = api_client.get(
        "/api/v1/me/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_CLIENT_DEVICE="Desktop App",
        HTTP_X_CLIENT_PLATFORM="web",
    )
    assert err_resp.status_code == 500
    assert err_resp.json()["error"]["code"] == "internal_server_error"

    # Whole atomic transaction rolled back: zero partial profile/privacy/identity rows persisted.
    assert UserProfile.objects.filter(auth_user_id=user_id).count() == 0
    assert PrivacySettings.objects.filter(auth_user_id=user_id).count() == 0
    assert PrivateIdentityMapping.objects.filter(auth_user_id=user_id).count() == 0

    # Retry once transient issue resolves succeeds cleanly with consistent single rows.
    monkeypatch.setattr(UserDevice.objects, "get_or_create", original_device_get_or_create)
    ok_resp = api_client.get(
        "/api/v1/me/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_CLIENT_DEVICE="Desktop App",
        HTTP_X_CLIENT_PLATFORM="web",
    )
    assert ok_resp.status_code == 200
    assert UserProfile.objects.filter(auth_user_id=user_id).count() == 1
    assert PrivacySettings.objects.filter(auth_user_id=user_id).count() == 1
    assert PrivateIdentityMapping.objects.filter(auth_user_id=user_id).count() == 1
    assert UserDevice.objects.filter(auth_user_id=user_id).count() == 1
