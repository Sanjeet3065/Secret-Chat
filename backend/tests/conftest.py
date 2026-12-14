"""Shared pytest fixtures: ephemeral ECDSA P-256 keys, JWKS payloads, and fake Redis."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from rest_framework.test import APIClient

from apps.common.authentication import default_jwt_verifier


class InMemoryFakeRedis:
    """Thread-safe test stand-in implementing Redis commands used by Phase 04."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}

    def _purge_if_expired(self, key: str) -> None:
        entry = self._store.get(key)
        if entry is None:
            return
        _val, expires_at = entry
        if expires_at is not None and time.monotonic() >= expires_at:
            del self._store[key]

    def ping(self) -> bool:
        return True

    def setex(self, key: str, ttl: int, value: str) -> bool:
        self._store[key] = (str(value), time.monotonic() + float(ttl))
        return True

    def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool:
        self._purge_if_expired(key)
        if nx and key in self._store:
            return False
        expires_at = (time.monotonic() + float(ex)) if ex is not None else None
        self._store[key] = (str(value), expires_at)
        return True

    def get(self, key: str) -> str | None:
        self._purge_if_expired(key)
        entry = self._store.get(key)
        return entry[0] if entry else None

    def getdel(self, key: str) -> str | None:
        self._purge_if_expired(key)
        entry = self._store.pop(key, None)
        return entry[0] if entry else None

    def exists(self, key: str) -> int:
        self._purge_if_expired(key)
        return 1 if key in self._store else 0

    def delete(self, key: str) -> int:
        return 1 if self._store.pop(key, None) is not None else 0

    def incr(self, key: str) -> int:
        self._purge_if_expired(key)
        current = int(self._store[key][0]) if key in self._store else 0
        expires_at = self._store[key][1] if key in self._store else None
        nxt = current + 1
        self._store[key] = (str(nxt), expires_at)
        return nxt

    def decr(self, key: str) -> int:
        self._purge_if_expired(key)
        current = int(self._store[key][0]) if key in self._store else 0
        expires_at = self._store[key][1] if key in self._store else None
        nxt = current - 1
        self._store[key] = (str(nxt), expires_at)
        return nxt

    def expire(self, key: str, ttl: int) -> bool:
        self._purge_if_expired(key)
        if key not in self._store:
            return False
        val, _ = self._store[key]
        self._store[key] = (val, time.monotonic() + float(ttl))
        return True

    def ttl(self, key: str) -> int:
        self._purge_if_expired(key)
        entry = self._store.get(key)
        if entry is None:
            return -2
        if entry[1] is None:
            return -1
        return max(0, int(entry[1] - time.monotonic()))


def _generate_ec_jwk_pair(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_json = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_json["kid"] = kid
    jwk_json["use"] = "sig"
    jwk_json["alg"] = "ES256"
    return private_key, jwk_json


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> InMemoryFakeRedis:
    store = InMemoryFakeRedis()
    monkeypatch.setattr("apps.common.redis_client.get_redis_client", lambda: store)
    monkeypatch.setattr("apps.common.rate_limit.get_redis_client", lambda: store)
    monkeypatch.setattr("apps.common.ws_auth.require_redis_client", lambda: store)
    monkeypatch.setattr(
        "apps.common.authentication.is_session_revoked",
        lambda ref: False if not ref else bool(store.exists(f"pmp:revoked:session:{ref}")),
    )
    return store


@pytest.fixture
def jwt_keys(monkeypatch: pytest.MonkeyPatch, settings: Any) -> dict[str, Any]:
    priv_1, jwk_1 = _generate_ec_jwk_pair("kid-primary-1")
    priv_2, jwk_2 = _generate_ec_jwk_pair("kid-rotated-2")

    jwks_state = {"keys": [jwk_1]}
    fetch_calls = {"count": 0}

    def fake_fetch(_url: str) -> dict[str, Any]:
        fetch_calls["count"] += 1
        return {"keys": list(jwks_state["keys"])}

    default_jwt_verifier.reset_cache()
    monkeypatch.setattr(default_jwt_verifier, "_jwks_fetcher", fake_fetch)

    def mint_token(
        *,
        sub: str | None = None,
        iss: str | None = None,
        aud: str | None = "authenticated",
        role: str = "authenticated",
        exp_offset: int = 3600,
        nbf_offset: int | None = None,
        kid: str = "kid-primary-1",
        alg: str = "ES256",
        private_key: Any = None,
        session_id: str | None = None,
        phone: str | None = None,
        extra_claims: dict[str, Any] | None = None,
    ) -> str:
        now = int(time.time())
        payload: dict[str, Any] = {
            "exp": now + exp_offset,
            "iat": now,
            "role": role,
        }
        if sub is not None:
            payload["sub"] = sub
        if iss is not None:
            payload["iss"] = iss
        else:
            payload["iss"] = settings.SUPABASE_JWT_ISSUER
        if aud is not None:
            payload["aud"] = aud
        if nbf_offset is not None:
            payload["nbf"] = now + nbf_offset
        if session_id is not None:
            payload["session_id"] = session_id
        if phone is not None:
            payload["phone"] = phone
        if extra_claims:
            payload.update(extra_claims)

        key = private_key or (priv_2 if kid == "kid-rotated-2" else priv_1)
        return jwt.encode(payload, key, algorithm=alg, headers={"kid": kid})

    yield {
        "priv_1": priv_1,
        "jwk_1": jwk_1,
        "priv_2": priv_2,
        "jwk_2": jwk_2,
        "jwks_state": jwks_state,
        "fetch_calls": fetch_calls,
        "mint_token": mint_token,
    }
    default_jwt_verifier.reset_cache()


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def make_user_uuid() -> Any:
    return lambda: str(uuid.uuid4())
