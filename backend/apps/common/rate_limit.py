"""Redis-backed fixed-window rate limiter with explicit expiry and fail-safe outage handling."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import redis
from django.conf import settings
from rest_framework.exceptions import APIException, Throttled

from apps.common.redis_client import (
    RedisUnavailableError,
    build_redis_key,
    get_redis_client,
    hash_identifier,
)

logger = logging.getLogger(__name__)


class RateLimitUnavailableError(APIException):
    """Fail-safe 503 raised when a configured Redis rate-limit backend is unavailable."""

    status_code = 503
    default_detail = "Rate limiting coordination service is temporarily unavailable."
    default_code = "rate_limiter_unavailable"


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int
    unavailable: bool = False
    mode: str = "enforced"


def check_rate_limit(
    *,
    scope: str,
    actor: str,
    limit: int,
    window_seconds: int,
    client: redis.Redis[str] | None = None,
    fail_open_when_unconfigured: bool | None = None,
    fail_open_on_error: bool | None = None,
) -> RateLimitResult:
    """
    Increment rate-limit bucket in Redis using INCR + bounded EXPIRE.
    Separates intentionally unconfigured local dev from configured Redis runtime failures.
    Never silently permits traffic on a live Redis outage when fail_open_on_error is False.
    """
    unconfigured_fail_open = (
        bool(getattr(settings, "RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED", True))
        if fail_open_when_unconfigured is None
        else fail_open_when_unconfigured
    )
    error_fail_open = (
        bool(getattr(settings, "RATE_LIMIT_FAIL_OPEN_ON_ERROR", False))
        if fail_open_on_error is None
        else fail_open_on_error
    )

    try:
        target = client if client is not None else get_redis_client()
    except RedisUnavailableError as exc:
        logger.error("Redis rate limiter configuration error (%s).", type(exc).__name__)
        if error_fail_open:
            return RateLimitResult(
                allowed=True,
                remaining=limit,
                retry_after_seconds=0,
                unavailable=True,
                mode="degraded_bypass",
            )
        return RateLimitResult(
            allowed=False,
            remaining=0,
            retry_after_seconds=window_seconds,
            unavailable=True,
            mode="degraded_blocked",
        )

    if target is None:
        if unconfigured_fail_open:
            return RateLimitResult(
                allowed=True,
                remaining=limit,
                retry_after_seconds=0,
                unavailable=False,
                mode="unconfigured_bypass",
            )
        return RateLimitResult(
            allowed=False,
            remaining=0,
            retry_after_seconds=window_seconds,
            unavailable=True,
            mode="unconfigured_blocked",
        )

    actor_digest = hash_identifier(actor)
    key = build_redis_key("rl", scope, actor_digest)
    try:
        current = int(target.incr(key))
        if current == 1:
            target.expire(key, window_seconds)
        ttl = int(target.ttl(key) or window_seconds)
        if ttl < 0:
            target.expire(key, window_seconds)
            ttl = window_seconds
        if current > limit:
            return RateLimitResult(
                allowed=False,
                remaining=0,
                retry_after_seconds=max(1, ttl),
                unavailable=False,
                mode="enforced",
            )
        return RateLimitResult(
            allowed=True,
            remaining=max(0, limit - current),
            retry_after_seconds=0,
            unavailable=False,
            mode="enforced",
        )
    except redis.RedisError as exc:
        logger.warning("Redis rate limiter unavailable (%s).", type(exc).__name__)
        if error_fail_open:
            return RateLimitResult(
                allowed=True,
                remaining=limit,
                retry_after_seconds=0,
                unavailable=True,
                mode="degraded_bypass",
            )
        return RateLimitResult(
            allowed=False,
            remaining=0,
            retry_after_seconds=window_seconds,
            unavailable=True,
            mode="degraded_blocked",
        )


def enforce_rate_limit(
    *,
    scope: str,
    actor: str,
    limit: int,
    window_seconds: int,
    client: redis.Redis[str] | None = None,
    fail_open_when_unconfigured: bool | None = None,
    fail_open_on_error: bool | None = None,
) -> None:
    """
    Enforce request rate ceiling:
    - Raises DRF 429 Throttled when a caller exceeds the configured limit.
    - Raises 503 RateLimitUnavailableError when a configured Redis backend fails closed.
    """
    result = check_rate_limit(
        scope=scope,
        actor=actor,
        limit=limit,
        window_seconds=window_seconds,
        client=client,
        fail_open_when_unconfigured=fail_open_when_unconfigured,
        fail_open_on_error=fail_open_on_error,
    )
    if not result.allowed:
        if result.unavailable:
            raise RateLimitUnavailableError()
        raise Throttled(wait=result.retry_after_seconds)
