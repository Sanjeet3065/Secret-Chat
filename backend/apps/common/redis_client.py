"""Upstash Redis (TLS) pooled client wrapper, key conventions, and safe error handling."""

from __future__ import annotations

import atexit
import hashlib
import logging
import threading
from typing import Any

import redis
from django.conf import settings

logger = logging.getLogger(__name__)

_CLIENT_LOCK = threading.Lock()
_CACHED_CLIENT: redis.Redis[str] | None = None
_CACHED_CONFIG: tuple[str, float, float, int, int] | None = None


class RedisUnavailableError(RuntimeError):
    """Raised when Redis is unconfigured, misconfigured, or unreachable."""


def build_redis_key(*parts: str) -> str:
    """Build consistently namespaced Redis keys (`pmp:<domain>:<id>`)."""
    cleaned = [part.strip(":") for part in parts if part and part.strip(":")]
    return "pmp:" + ":".join(cleaned)


def hash_identifier(raw_value: str) -> str:
    """One-way SHA-256 hex digest for tickets, session refs, or rate-limit actors."""
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def _close_client_quietly(client: redis.Redis[str] | None) -> None:
    if client is None:
        return
    try:
        client.close()
    except (redis.RedisError, OSError):
        pass
    try:
        pool = getattr(client, "connection_pool", None)
        if pool is not None:
            pool.disconnect(inuse_connections=False)
    except (redis.RedisError, OSError):
        pass


def close_redis_client() -> None:
    """Close and discard the cached module-level Redis client/pool safely."""
    global _CACHED_CLIENT, _CACHED_CONFIG
    with _CLIENT_LOCK:
        stale_client = _CACHED_CLIENT
        _CACHED_CLIENT = None
        _CACHED_CONFIG = None
    _close_client_quietly(stale_client)


atexit.register(close_redis_client)


def get_redis_client() -> redis.Redis[str] | None:
    """
    Return the shared pooled Redis client, recreating it only when configuration changes,
    or return None if UPSTASH_REDIS_URL is intentionally unset.
    """
    global _CACHED_CLIENT, _CACHED_CONFIG

    redis_url = (getattr(settings, "UPSTASH_REDIS_URL", "") or "").strip()
    if not redis_url:
        close_redis_client()
        return None

    if getattr(settings, "REQUIRE_REDIS_TLS", False) and not redis_url.startswith("rediss://"):
        close_redis_client()
        raise RedisUnavailableError("Production Redis configuration requires TLS (rediss://).")

    socket_timeout = float(getattr(settings, "REDIS_SOCKET_TIMEOUT_SECONDS", 2.0))
    connect_timeout = float(getattr(settings, "REDIS_CONNECT_TIMEOUT_SECONDS", 2.0))
    health_check_interval = int(getattr(settings, "REDIS_HEALTH_CHECK_INTERVAL_SECONDS", 30))
    max_connections = int(getattr(settings, "REDIS_MAX_CONNECTIONS", 20))
    desired_config = (
        redis_url,
        socket_timeout,
        connect_timeout,
        health_check_interval,
        max_connections,
    )

    stale_client: redis.Redis[str] | None = None
    with _CLIENT_LOCK:
        if _CACHED_CLIENT is not None and _CACHED_CONFIG == desired_config:
            return _CACHED_CLIENT

        stale_client = _CACHED_CLIENT
        new_client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_timeout=socket_timeout,
            socket_connect_timeout=connect_timeout,
            retry_on_timeout=False,
            health_check_interval=health_check_interval,
            max_connections=max_connections,
        )
        _CACHED_CLIENT = new_client
        _CACHED_CONFIG = desired_config

    if stale_client is not None:
        _close_client_quietly(stale_client)

    return new_client


def require_redis_client() -> redis.Redis[str]:
    """Return the shared pooled Redis client or raise RedisUnavailableError."""
    client = get_redis_client()
    if client is None:
        raise RedisUnavailableError("Redis service URL is not configured.")
    return client


def check_redis_health(client: redis.Redis[str] | None = None) -> tuple[bool, str]:
    """Probe Redis connectivity safely without leaking connection strings."""
    try:
        target = client if client is not None else get_redis_client()
    except RedisUnavailableError as exc:
        logger.warning("Redis health check configuration error: %s", type(exc).__name__)
        return False, "misconfigured"

    if target is None:
        return False, "unconfigured"
    try:
        pong = bool(target.ping())
        return pong, "ok" if pong else "unreachable"
    except redis.RedisError as exc:
        logger.warning("Redis health check failed: %s", type(exc).__name__)
        return False, "unreachable"


def mark_session_revoked(
    session_reference: str,
    *,
    ttl_seconds: int = 3600,
    client: redis.Redis[str] | None = None,
) -> bool:
    """Write short-lived revocation marker by hashed session_reference."""
    try:
        target = client if client is not None else get_redis_client()
    except RedisUnavailableError:
        logger.warning("Failed to persist Redis session revocation marker (TLS/config invalid).")
        return False
    if target is None or not session_reference:
        return False
    bounded_ttl = max(60, min(int(ttl_seconds), 86400))
    key = build_redis_key("revoked", "session", session_reference)
    try:
        target.setex(key, bounded_ttl, "1")
        return True
    except redis.RedisError:
        logger.warning("Failed to persist Redis session revocation marker.")
        return False


def is_session_revoked(
    session_reference: str | None,
    *,
    client: redis.Redis[str] | None = None,
) -> bool:
    """Check Redis revocation blocklist cleanly; fail closed when configured Redis errors."""
    if not session_reference:
        return False
    target = client if client is not None else get_redis_client()
    if target is None:
        return False
    key = build_redis_key("revoked", "session", session_reference)
    try:
        return bool(target.exists(key))
    except redis.RedisError as exc:
        logger.error("Redis revocation check error (%s); failing closed.", type(exc).__name__)
        raise RedisUnavailableError("Session revocation check unavailable.") from exc


def safe_get_json_value(client: Any, key: str) -> str | None:
    """Consume a key safely using atomic GETDEL when supported."""
    if hasattr(client, "getdel"):
        return client.getdel(key)
    pipe = client.pipeline()
    pipe.get(key)
    pipe.delete(key)
    values = pipe.execute()
    return values[0] if values else None
