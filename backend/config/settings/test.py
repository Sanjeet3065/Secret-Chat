"""Automated pytest settings using isolated ephemeral secrets and SQLite/test DB."""

from __future__ import annotations

import os
import secrets

from config.env import parse_bool as _parse_bool_env
from config.settings.base import *  # noqa: F401, F403
from config.settings.base import build_postgres_database_config

DEBUG = False
SECRET_KEY = (os.getenv("DJANGO_SECRET_KEY") or "").strip() or secrets.token_urlsafe(48)
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"]

SUPABASE_URL = (os.getenv("SUPABASE_URL") or "https://example-project.supabase.co").rstrip("/")
SUPABASE_JWT_ISSUER = (
    os.getenv("SUPABASE_JWT_ISSUER") or f"{SUPABASE_URL}/auth/v1"
).rstrip("/")
SUPABASE_JWKS_URL = (
    os.getenv("SUPABASE_JWKS_URL") or f"{SUPABASE_JWT_ISSUER}/.well-known/jwks.json"
)
PHONE_HMAC_SECRET = (
    os.getenv("PHONE_HMAC_SECRET") or "test-ephemeral-pepper-minimum-32-bytes-long!!"
).encode("utf-8")

CORS_ALLOWED_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
WS_ALLOWED_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]

def _build_test_postgres_url_config(raw_url: str) -> dict[str, object]:
    from urllib.parse import parse_qs, unquote, urlparse

    from django.core.exceptions import ImproperlyConfigured

    from config.env import parse_bool

    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise ImproperlyConfigured(
            "TEST_POSTGRES_URL must use postgres:// or postgresql:// with a valid hostname."
        )
    qs = parse_qs(parsed.query)
    port = int(parsed.port or 5432)
    sslmode = (qs.get("sslmode") or [os.getenv("SUPABASE_DB_SSLMODE") or "require"])[0]
    tx_pooling = port == 6543 or parse_bool(
        os.getenv("SUPABASE_DB_TRANSACTION_POOLING"), default=False
    )
    options: dict[str, object] = {
        "sslmode": sslmode,
        "connect_timeout": 10,
    }
    if tx_pooling:
        options["prepare_threshold"] = None
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote((parsed.path or "").lstrip("/")) or "postgres",
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname,
        "PORT": str(port),
        "CONN_MAX_AGE": 0 if tx_pooling else 60,
        "CONN_HEALTH_CHECKS": True,
        "DISABLE_SERVER_SIDE_CURSORS": tx_pooling,
        "OPTIONS": options,
    }


if (os.getenv("TEST_POSTGRES_URL") or "").strip():
    DATABASES = {"default": _build_test_postgres_url_config(os.environ["TEST_POSTGRES_URL"])}
elif _parse_bool_env(os.getenv("DJANGO_TEST_USE_POSTGRES"), default=False) and (
    os.getenv("SUPABASE_DB_HOST") or ""
).strip():
    DATABASES = {"default": build_postgres_database_config()}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }

UPSTASH_REDIS_URL = (
    (os.getenv("UPSTASH_REDIS_URL") or "").strip()
    if _parse_bool_env(os.getenv("DJANGO_TEST_USE_REDIS"), default=False)
    else ""
)
REQUIRE_REDIS_TLS = False

_USE_LIVEKIT_IN_TEST = _parse_bool_env(os.getenv("DJANGO_TEST_USE_LIVEKIT"), default=False)
LIVEKIT_URL = (os.getenv("LIVEKIT_URL") or "").strip().rstrip("/") if _USE_LIVEKIT_IN_TEST else ""
LIVEKIT_API_KEY = (os.getenv("LIVEKIT_API_KEY") or "").strip() if _USE_LIVEKIT_IN_TEST else ""
LIVEKIT_API_SECRET = (os.getenv("LIVEKIT_API_SECRET") or "").strip() if _USE_LIVEKIT_IN_TEST else ""

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels.layers.InMemoryChannelLayer",
    }
}
