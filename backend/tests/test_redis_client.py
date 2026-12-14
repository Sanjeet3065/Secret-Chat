"""Upstash Redis client wrapper, TLS config, TTL, revocation, and rate-limit tests."""

from __future__ import annotations

import uuid

import pytest
import redis
from rest_framework.exceptions import Throttled

from apps.common.rate_limit import RateLimitUnavailableError, check_rate_limit, enforce_rate_limit
from apps.common.redis_client import (
    RedisUnavailableError,
    build_redis_key,
    check_redis_health,
    close_redis_client,
    get_redis_client,
    hash_identifier,
    is_session_revoked,
    mark_session_revoked,
    require_redis_client,
)


def test_unconfigured_redis_returns_safe_status_and_require_fails_closed(settings: object) -> None:
    settings.UPSTASH_REDIS_URL = ""
    healthy, status_label = check_redis_health()
    assert healthy is False
    assert status_label == "unconfigured"

    with pytest.raises(RedisUnavailableError):
        require_redis_client()


def test_redis_key_conventions_and_revocation_ttl_and_failure_handling(fake_redis: object) -> None:
    assert build_redis_key("revoked", "session", "abc") == "pmp:revoked:session:abc"
    sess_ref = hash_identifier("session-uuid-1234")
    assert is_session_revoked(sess_ref) is False

    assert mark_session_revoked(sess_ref, ttl_seconds=120) is True
    assert is_session_revoked(sess_ref) is True
    assert fake_redis.ttl(f"pmp:revoked:session:{sess_ref}") > 0

    class BrokenRedis:
        def exists(self, _k: str) -> int:
            raise redis.ConnectionError("socket timeout")

        def ping(self) -> bool:
            raise redis.ConnectionError("socket timeout")

    broken = BrokenRedis()
    healthy, msg = check_redis_health(client=broken)  # type: ignore[arg-type]
    assert healthy is False
    assert msg == "unreachable"

    with pytest.raises(RedisUnavailableError):
        is_session_revoked(sess_ref, client=broken)  # type: ignore[arg-type]


def test_rate_limit_enforces_ceiling_and_sets_ttl(fake_redis: object) -> None:
    actor = str(uuid.uuid4())
    for idx in range(3):
        res = check_rate_limit(scope="test_scope", actor=actor, limit=3, window_seconds=45)
        assert res.allowed is True
        assert res.remaining == 2 - idx

    with pytest.raises(Throttled):
        enforce_rate_limit(scope="test_scope", actor=actor, limit=3, window_seconds=45)

    actor_key = f"pmp:rl:test_scope:{hash_identifier(actor)}"
    assert fake_redis.ttl(actor_key) > 0


@pytest.mark.django_db
def test_revoked_session_blocks_previously_valid_jwt_immediately(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    session_id = str(uuid.uuid4())
    sess_ref = hash_identifier(session_id)
    token = jwt_keys["mint_token"](sub=str(uuid.uuid4()), session_id=session_id)

    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}").status_code == 200
    mark_session_revoked(sess_ref, ttl_seconds=600, client=fake_redis)
    assert api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}").status_code == 401


def test_redis_client_reuses_pooled_instance_handles_invalidation_and_tls(
    monkeypatch: pytest.MonkeyPatch,
    settings: object,
) -> None:
    created_clients: list[object] = []

    class _FakePool:
        def __init__(self) -> None:
            self.disconnected = False

        def disconnect(self, *, inuse_connections: bool = True) -> None:
            self.disconnected = True

    class _FakePooledRedis:
        def __init__(self, url: str) -> None:
            self.url = url
            self.closed = False
            self.connection_pool = _FakePool()

        def close(self) -> None:
            self.closed = True

    def fake_from_url(url: str, **_kwargs: object) -> _FakePooledRedis:
        client = _FakePooledRedis(url)
        created_clients.append(client)
        return client

    monkeypatch.setattr("apps.common.redis_client.redis.Redis.from_url", fake_from_url)
    close_redis_client()
    try:
        settings.UPSTASH_REDIS_URL = "rediss://default:tok@one.upstash.io:6379"
        c1 = get_redis_client()
        c2 = get_redis_client()
        assert c1 is c2
        assert len(created_clients) == 1

        # Configuration change closes stale pool and builds new pooled client cleanly.
        settings.UPSTASH_REDIS_URL = "rediss://default:tok@two.upstash.io:6379"
        c3 = get_redis_client()
        assert c3 is not c1
        assert len(created_clients) == 2
        assert c1.closed is True
        assert c1.connection_pool.disconnected is True

        # Explicit shutdown cleanup closes active client.
        close_redis_client()
        assert c3.closed is True
        assert c3.connection_pool.disconnected is True

        # Production TLS enforcement blocks non-TLS redis:// URLs.
        settings.REQUIRE_REDIS_TLS = True
        settings.UPSTASH_REDIS_URL = "redis://localhost:6379"
        with pytest.raises(RedisUnavailableError, match="TLS"):
            get_redis_client()
    finally:
        close_redis_client()


@pytest.mark.django_db
def test_rate_limiter_three_scenarios_dev_unconfigured_healthy_and_outage_failsafe(
    api_client: object,
    jwt_keys: dict,
    monkeypatch: pytest.MonkeyPatch,
    settings: object,
) -> None:
    actor = str(uuid.uuid4())
    close_redis_client()

    # Scenario 1A: Redis intentionally unconfigured in local development -> allowed.
    settings.UPSTASH_REDIS_URL = ""
    settings.RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = True
    dev_res = check_rate_limit(scope="profile_read", actor=actor, limit=2, window_seconds=60)
    assert dev_res.allowed is True
    assert dev_res.mode == "unconfigured_bypass"
    enforce_rate_limit(scope="profile_read", actor=actor, limit=2, window_seconds=60)

    # Scenario 1B: Unconfigured when fail-closed in production config -> blocked / 503.
    settings.RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = False
    prod_unconf = check_rate_limit(scope="profile_read", actor=actor, limit=2, window_seconds=60)
    assert prod_unconf.allowed is False
    assert prod_unconf.unavailable is True
    assert prod_unconf.mode == "unconfigured_blocked"
    with pytest.raises(RateLimitUnavailableError):
        enforce_rate_limit(scope="profile_read", actor=actor, limit=2, window_seconds=60)

    # Scenario 3: Configured Redis times out / raises RedisError -> fails safe (503, never allow).
    class BrokenRateLimitRedis:
        def exists(self, _k: str) -> int:
            return 0

        def incr(self, _k: str) -> int:
            raise redis.TimeoutError("Upstash socket read timed out")

    broken = BrokenRateLimitRedis()
    settings.RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = True
    settings.RATE_LIMIT_FAIL_OPEN_ON_ERROR = False

    outage_res = check_rate_limit(
        scope="profile_read",
        actor=actor,
        limit=2,
        window_seconds=60,
        client=broken,  # type: ignore[arg-type]
    )
    assert outage_res.allowed is False
    assert outage_res.unavailable is True
    assert outage_res.mode == "degraded_blocked"

    with pytest.raises(RateLimitUnavailableError):
        enforce_rate_limit(
            scope="profile_read",
            actor=actor,
            limit=2,
            window_seconds=60,
            client=broken,  # type: ignore[arg-type]
        )

    # Protected REST endpoint returns 503 instead of bypassing rate limiting on Redis outage.
    token = jwt_keys["mint_token"](sub=actor)
    monkeypatch.setattr("apps.common.redis_client.get_redis_client", lambda: broken)
    monkeypatch.setattr("apps.common.rate_limit.get_redis_client", lambda: broken)
    monkeypatch.setattr("apps.common.authentication.is_session_revoked", lambda _ref: False)
    resp = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "rate_limiter_unavailable"
