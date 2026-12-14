"""Independent Supabase JWT signature, claims, JWKS caching, and rotation tests."""

from __future__ import annotations

import urllib.error
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from apps.common.authentication import default_jwt_verifier


@pytest.mark.django_db
def test_valid_supabase_jwt_authenticates(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = str(uuid.uuid4())
    token = jwt_keys["mint_token"](sub=user_id, session_id=str(uuid.uuid4()))

    resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert resp.status_code == 200
    assert resp.json()["display_name"] == "Member"


@pytest.mark.django_db
def test_invalid_signature_rejected(api_client: object, jwt_keys: dict, fake_redis: object) -> None:
    wrong_key = ec.generate_private_key(ec.SECP256R1())
    token = jwt_keys["mint_token"](sub=str(uuid.uuid4()), private_key=wrong_key)

    resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert resp.status_code == 401


@pytest.mark.django_db
def test_expired_token_rejected(api_client: object, jwt_keys: dict, fake_redis: object) -> None:
    token = jwt_keys["mint_token"](sub=str(uuid.uuid4()), exp_offset=-120)

    resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert resp.status_code == 401


@pytest.mark.django_db
def test_wrong_issuer_and_wrong_audience_rejected(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    bad_iss = jwt_keys["mint_token"](sub=str(uuid.uuid4()), iss="https://evil.example.com/auth/v1")
    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {bad_iss}").status_code == 401

    bad_aud = jwt_keys["mint_token"](sub=str(uuid.uuid4()), aud="service_role")
    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {bad_aud}").status_code == 401


@pytest.mark.django_db
def test_missing_subject_and_non_authenticated_role_rejected(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    missing_sub = jwt_keys["mint_token"](sub=None)
    assert (
        api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {missing_sub}").status_code
        == 401
    )

    anon_role = jwt_keys["mint_token"](
        sub=str(uuid.uuid4()),
        role="anon",
        extra_claims={"user_metadata": {"role": "admin"}},
    )
    assert (
        api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {anon_role}").status_code == 401
    )


@pytest.mark.django_db
def test_unsupported_algorithms_rejected_fail_closed(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    hs_token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "iss": "https://example-project.supabase.co/auth/v1",
            "aud": "authenticated",
            "role": "authenticated",
            "exp": 9999999999,
        },
        "symmetric-secret-attack-padding-to-32-bytes",
        algorithm="HS256",
        headers={"kid": "kid-primary-1"},
    )
    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {hs_token}").status_code == 401


@pytest.mark.django_db
def test_unknown_kid_and_jwks_outage_fail_closed(
    api_client: object,
    jwt_keys: dict,
    monkeypatch: pytest.MonkeyPatch,
    fake_redis: object,
) -> None:
    unknown_kid_tok = jwt_keys["mint_token"](sub=str(uuid.uuid4()), kid="kid-unknown-99")
    assert (
        api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {unknown_kid_tok}").status_code
        == 401
    )

    default_jwt_verifier.reset_cache()
    monkeypatch.setattr(
        default_jwt_verifier,
        "_jwks_fetcher",
        lambda _url: (_ for _ in ()).throw(urllib.error.URLError("timeout")),
    )
    valid_tok = jwt_keys["mint_token"](sub=str(uuid.uuid4()))
    assert (
        api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {valid_tok}").status_code == 401
    )


@pytest.mark.django_db
def test_jwks_caching_and_key_rotation_refresh(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = str(uuid.uuid4())
    t1 = jwt_keys["mint_token"](sub=user_id, kid="kid-primary-1")
    t1_b = jwt_keys["mint_token"](sub=user_id, kid="kid-primary-1")

    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {t1}").status_code == 200
    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {t1_b}").status_code == 200
    # Warm JWKS cache reused without repeat fetch
    assert jwt_keys["fetch_calls"]["count"] == 1

    # Rotate key on Supabase JWKS
    jwt_keys["jwks_state"]["keys"] = [jwt_keys["jwk_2"]]
    rotated_tok = jwt_keys["mint_token"](
        sub=user_id,
        kid="kid-rotated-2",
        private_key=jwt_keys["priv_2"],
    )
    resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {rotated_tok}")
    assert resp.status_code == 200
    assert jwt_keys["fetch_calls"]["count"] == 2


@pytest.mark.django_db
def test_unknown_kid_cooldown_prevents_jwks_flood_and_preserves_rotation_after_cooldown(
    api_client: object,
    jwt_keys: dict,
    monkeypatch: pytest.MonkeyPatch,
    settings: object,
    fake_redis: object,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr("apps.common.authentication.time.monotonic", lambda: clock["now"])
    settings.AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS = 15

    user_id = str(uuid.uuid4())
    valid_tok = jwt_keys["mint_token"](sub=user_id, kid="kid-primary-1")
    ok_resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {valid_tok}")
    assert ok_resp.status_code == 200
    assert jwt_keys["fetch_calls"]["count"] == 1

    # Repeated attacker unknown/forged kids within cooldown trigger at most ONE JWKS refresh.
    for index in range(10):
        forged_tok = jwt_keys["mint_token"](sub=user_id, kid=f"kid-forged-{index}")
        resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {forged_tok}")
        assert resp.status_code == 401
        clock["now"] += 0.5

    assert jwt_keys["fetch_calls"]["count"] == 2

    # Same unknown kid replay still rejected fail-closed with zero additional fetches.
    replay_forged = jwt_keys["mint_token"](sub=user_id, kid="kid-forged-0")
    replay_resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {replay_forged}")
    assert replay_resp.status_code == 401
    assert jwt_keys["fetch_calls"]["count"] == 2

    # After cooldown expires, legitimate signing key rotation succeeds seamlessly.
    clock["now"] += 20.0
    jwt_keys["jwks_state"]["keys"] = [jwt_keys["jwk_2"]]
    rotated_tok = jwt_keys["mint_token"](
        sub=user_id,
        kid="kid-rotated-2",
        private_key=jwt_keys["priv_2"],
    )
    rotated_resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {rotated_tok}")
    assert rotated_resp.status_code == 200
    assert jwt_keys["fetch_calls"]["count"] == 3
