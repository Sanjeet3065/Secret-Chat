"""Validated environment parsing and startup checks for backend configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured


def parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ImproperlyConfigured(f"Invalid boolean environment value: {raw!r}")


def parse_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def parse_int(raw: str | None, default: int, *, minimum: int = 1) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ImproperlyConfigured(f"Expected integer setting, got {raw!r}") from exc
    if value < minimum:
        raise ImproperlyConfigured(f"Integer setting must be >= {minimum}, got {value}")
    return value


def derive_supabase_issuer(supabase_url: str, explicit_issuer: str | None = None) -> str:
    if explicit_issuer and explicit_issuer.strip():
        return explicit_issuer.strip().rstrip("/")
    base = supabase_url.strip().rstrip("/")
    if not base:
        return ""
    return f"{base}/auth/v1"


def derive_supabase_jwks_url(supabase_url: str, explicit_jwks: str | None = None) -> str:
    if explicit_jwks and explicit_jwks.strip():
        return explicit_jwks.strip()
    issuer = derive_supabase_issuer(supabase_url)
    if not issuer:
        return ""
    return f"{issuer}/.well-known/jwks.json"


def _is_valid_http_url(url: str, *, require_https: bool) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    allowed_schemes = {"https"} if require_https else {"http", "https"}
    return parsed.scheme in allowed_schemes and bool(parsed.netloc)


def validate_runtime_env(mode: str, environ: Mapping[str, str] | None = None) -> None:
    """Validate mandatory configuration and security invariants for a runtime mode."""
    env = os.environ if environ is None else environ

    if mode == "production":
        secret_key = (env.get("DJANGO_SECRET_KEY") or "").strip()
        if len(secret_key) < 32:
            raise ImproperlyConfigured(
                "Production requires DJANGO_SECRET_KEY with at least 32 characters."
            )

        if parse_bool(env.get("DJANGO_DEBUG"), default=False):
            raise ImproperlyConfigured("DJANGO_DEBUG must be False in production.")

        allowed_hosts = parse_csv(env.get("DJANGO_ALLOWED_HOSTS"))
        if not allowed_hosts or "*" in allowed_hosts:
            raise ImproperlyConfigured(
                "Production requires explicit non-wildcard DJANGO_ALLOWED_HOSTS."
            )

        cors_origins = parse_csv(env.get("DJANGO_CORS_ALLOWED_ORIGINS"))
        if not cors_origins or "*" in cors_origins:
            raise ImproperlyConfigured(
                "Production requires explicit non-wildcard DJANGO_CORS_ALLOWED_ORIGINS."
            )
        if not all(_is_valid_http_url(origin, require_https=True) for origin in cors_origins):
            raise ImproperlyConfigured(
                "All DJANGO_CORS_ALLOWED_ORIGINS entries in production must use https:// URLs."
            )

        supabase_url = (env.get("SUPABASE_URL") or "").strip()
        if not _is_valid_http_url(supabase_url, require_https=True):
            raise ImproperlyConfigured("Production requires a valid https:// SUPABASE_URL.")

        jwks_url = derive_supabase_jwks_url(supabase_url, env.get("SUPABASE_JWKS_URL"))
        if not _is_valid_http_url(jwks_url, require_https=True):
            raise ImproperlyConfigured("Production requires a valid https:// SUPABASE_JWKS_URL.")

        for db_var in (
            "SUPABASE_DB_HOST",
            "SUPABASE_DB_NAME",
            "SUPABASE_DB_USER",
            "SUPABASE_DB_PASSWORD",
        ):
            if not (env.get(db_var) or "").strip():
                raise ImproperlyConfigured(f"Production requires {db_var} to be configured.")

        hmac_secret = (env.get("PHONE_HMAC_SECRET") or "").strip()
        if len(hmac_secret) < 32:
            raise ImproperlyConfigured(
                "Production requires PHONE_HMAC_SECRET with at least 32 characters."
            )

        redis_url = (env.get("UPSTASH_REDIS_URL") or "").strip()
        if not redis_url.startswith("rediss://"):
            raise ImproperlyConfigured(
                "Production requires TLS-encrypted UPSTASH_REDIS_URL starting with rediss://."
            )

        max_media_bytes = parse_int(
            env.get("MEDIA_MAX_FILE_SIZE_BYTES"), 25 * 1024 * 1024, minimum=1024
        )
        if max_media_bytes > 50 * 1024 * 1024:
            raise ImproperlyConfigured(
                "MEDIA_MAX_FILE_SIZE_BYTES cannot exceed 50 MB (52428800 bytes)."
            )

        scanner_backend = (env.get("MEDIA_SCANNER_BACKEND") or "disabled").strip().lower()
        if scanner_backend == "webhook":
            webhook_url = (env.get("MEDIA_SCANNER_WEBHOOK_URL") or "").strip()
            if not _is_valid_http_url(webhook_url, require_https=True):
                raise ImproperlyConfigured(
                    "MEDIA_SCANNER_WEBHOOK_URL must use https:// when "
                    "MEDIA_SCANNER_BACKEND=webhook."
                )

        livekit_url = (env.get("LIVEKIT_URL") or "").strip()
        if livekit_url:
            parsed_lk = urlparse(livekit_url)
            if parsed_lk.scheme not in {"wss", "https"} or not parsed_lk.netloc:
                raise ImproperlyConfigured(
                    "LIVEKIT_URL must use wss:// or https:// in production."
                )
        token_ttl = parse_int(env.get("LIVEKIT_TOKEN_TTL_SECONDS"), 90, minimum=30)
        if token_ttl > 300:
            raise ImproperlyConfigured("LIVEKIT_TOKEN_TTL_SECONDS cannot exceed 300 seconds.")
        max_group_participants = parse_int(
            env.get("GROUP_AUDIO_CALL_MAX_PARTICIPANTS"), 12, minimum=2
        )
        if max_group_participants > 50:
            raise ImproperlyConfigured(
                "GROUP_AUDIO_CALL_MAX_PARTICIPANTS cannot exceed 50 participants."
            )
        return

    if mode == "development":
        hmac_secret = (env.get("PHONE_HMAC_SECRET") or "").strip()
        if hmac_secret and len(hmac_secret) < 16:
            raise ImproperlyConfigured(
                "PHONE_HMAC_SECRET must be at least 16 characters when provided."
            )
        supabase_url = (env.get("SUPABASE_URL") or "").strip()
        if supabase_url and not _is_valid_http_url(supabase_url, require_https=False):
            raise ImproperlyConfigured("SUPABASE_URL must be a valid http(s) URL when provided.")
        redis_url = (env.get("UPSTASH_REDIS_URL") or "").strip()
        if redis_url and not (
            redis_url.startswith("rediss://") or redis_url.startswith("redis://")
        ):
            raise ImproperlyConfigured(
                "UPSTASH_REDIS_URL must start with rediss:// or redis:// when provided."
            )
