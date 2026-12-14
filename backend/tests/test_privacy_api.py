"""PrivacySettings API defaults, owner-only updates, validation, and cross-user isolation."""

from __future__ import annotations

import uuid

import pytest


@pytest.mark.django_db
def test_privacy_defaults_favor_privacy(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    token = jwt_keys["mint_token"](sub=str(uuid.uuid4()))
    resp = api_client.get("/api/v1/me/privacy/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["group_add_permission"] == "invite_approval_only"
    assert data["last_seen_visibility"] == "nobody"
    assert data["read_receipts_enabled"] is False
    assert data["contact_discovery_enabled"] is False
    assert data["notification_content_visibility"] == "hidden"


@pytest.mark.django_db
def test_privacy_update_validation_and_cross_user_isolation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    tok_a = jwt_keys["mint_token"](sub=str(uuid.uuid4()))
    tok_b = jwt_keys["mint_token"](sub=str(uuid.uuid4()))

    patch_a = api_client.patch(
        "/api/v1/me/privacy/",
        {
            "group_add_permission": "nobody",
            "last_seen_visibility": "contacts",
            "read_receipts_enabled": True,
            "contact_discovery_enabled": True,
            "notification_content_visibility": "sender_only",
        },
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert patch_a.status_code == 200
    assert patch_a.json()["group_add_permission"] == "nobody"
    assert patch_a.json()["read_receipts_enabled"] is True

    # User B remains strictly isolated with untouched defaults
    resp_b = api_client.get("/api/v1/me/privacy/", HTTP_AUTHORIZATION=f"Bearer {tok_b}")
    assert resp_b.status_code == 200
    assert resp_b.json()["group_add_permission"] == "invite_approval_only"
    assert resp_b.json()["read_receipts_enabled"] is False

    # Invalid enum rejected
    bad_enum = api_client.patch(
        "/api/v1/me/privacy/",
        {"group_add_permission": "anyone_on_internet"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert bad_enum.status_code == 400

    # Extra unknown key rejected
    bad_key = api_client.patch(
        "/api/v1/me/privacy/",
        {"phone_visible": True},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert bad_key.status_code == 400
