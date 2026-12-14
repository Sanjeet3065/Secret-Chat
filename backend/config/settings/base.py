"""Shared base Django settings for Privacy Messaging Platform."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from config.env import (
    derive_supabase_issuer,
    derive_supabase_jwks_url,
    parse_bool,
    parse_csv,
    parse_int,
)

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Load backend/.env if present locally (no error when omitted in CI/tests).
load_dotenv(BASE_DIR / ".env", override=False)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "channels",
    "apps.common",
    "apps.accounts",
    "apps.profiles",
    "apps.privacy",
    "apps.devices",
    "apps.sessions",
    "apps.messaging",
    "apps.contacts",
    "apps.groups",
    "apps.media",
    "apps.calls",
    "apps.e2ee",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.common.db_context.TransactionRlsContextCleanupMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Authentication & Supabase JWT Verification Settings
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
SUPABASE_JWT_ISSUER = derive_supabase_issuer(SUPABASE_URL, os.getenv("SUPABASE_JWT_ISSUER"))
SUPABASE_JWKS_URL = derive_supabase_jwks_url(SUPABASE_URL, os.getenv("SUPABASE_JWKS_URL"))
SUPABASE_JWT_AUDIENCE = (os.getenv("SUPABASE_JWT_AUDIENCE") or "authenticated").strip()
SUPABASE_JWT_ALGORITHMS = parse_csv(os.getenv("SUPABASE_JWT_ALGORITHMS")) or ["ES256", "RS256"]
AUTH_JWKS_CACHE_TTL_SECONDS = parse_int(os.getenv("AUTH_JWKS_CACHE_TTL_SECONDS"), 600, minimum=30)
AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS = parse_int(
    os.getenv("AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS"), 15, minimum=1
)

# Direct Messaging Settings (Phase 05)
MESSAGE_MAX_LENGTH = parse_int(os.getenv("MESSAGE_MAX_LENGTH"), 4000, minimum=1)
MESSAGE_EDIT_WINDOW_SECONDS = parse_int(os.getenv("MESSAGE_EDIT_WINDOW_SECONDS"), 900, minimum=60)
RECIPIENT_TOKEN_TTL_SECONDS = parse_int(os.getenv("RECIPIENT_TOKEN_TTL_SECONDS"), 3600, minimum=60)

# Contacts & Group Settings (Phase 06)
CONTACT_MAX_PENDING_REQUESTS = parse_int(os.getenv("CONTACT_MAX_PENDING_REQUESTS"), 25, minimum=1)
CONTACT_REJECTION_COOLDOWN_DAYS = parse_int(
    os.getenv("CONTACT_REJECTION_COOLDOWN_DAYS"), 30, minimum=1
)
CONTACT_INVITE_DEFAULT_TTL_HOURS = parse_int(
    os.getenv("CONTACT_INVITE_DEFAULT_TTL_HOURS"), 72, minimum=1
)
CONTACT_INVITE_MAX_USES = parse_int(os.getenv("CONTACT_INVITE_MAX_USES"), 100, minimum=1)
GROUP_MAX_MEMBERS_DEFAULT = parse_int(os.getenv("GROUP_MAX_MEMBERS_DEFAULT"), 256, minimum=2)
GROUP_MAX_MEMBERS_CEILING = parse_int(os.getenv("GROUP_MAX_MEMBERS_CEILING"), 1024, minimum=2)

# Supabase Storage & Media Sharing Settings (Phase 07; server-only storage credentials)
SUPABASE_SERVICE_ROLE_KEY = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
SUPABASE_STORAGE_BUCKET_MEDIA = (
    os.getenv("SUPABASE_STORAGE_BUCKET_MEDIA") or "private-media"
).strip()
SUPABASE_STORAGE_BUCKET_GROUP_PHOTOS = (
    os.getenv("SUPABASE_STORAGE_BUCKET_GROUP_PHOTOS") or "private-group-photos"
).strip()
MEDIA_SIGNED_UPLOAD_TTL_SECONDS = parse_int(
    os.getenv("MEDIA_SIGNED_UPLOAD_TTL_SECONDS"), 300, minimum=30
)
MEDIA_SIGNED_DOWNLOAD_TTL_SECONDS = parse_int(
    os.getenv("MEDIA_SIGNED_DOWNLOAD_TTL_SECONDS"), 120, minimum=15
)
MEDIA_MAX_FILE_SIZE_BYTES = parse_int(
    os.getenv("MEDIA_MAX_FILE_SIZE_BYTES"), 25 * 1024 * 1024, minimum=1024
)
MEDIA_MAX_IMAGE_SIZE_BYTES = parse_int(
    os.getenv("MEDIA_MAX_IMAGE_SIZE_BYTES"), 15 * 1024 * 1024, minimum=1024
)
MEDIA_MAX_GROUP_PHOTO_SIZE_BYTES = parse_int(
    os.getenv("MEDIA_MAX_GROUP_PHOTO_SIZE_BYTES"), 5 * 1024 * 1024, minimum=1024
)
MEDIA_MAX_ATTACHMENTS_PER_MESSAGE = parse_int(
    os.getenv("MEDIA_MAX_ATTACHMENTS_PER_MESSAGE"), 10, minimum=1
)
MEDIA_ORPHAN_EXPIRY_MINUTES = parse_int(os.getenv("MEDIA_ORPHAN_EXPIRY_MINUTES"), 60, minimum=5)
MEDIA_MAX_IMAGE_PIXELS = parse_int(os.getenv("MEDIA_MAX_IMAGE_PIXELS"), 25_000_000, minimum=100_000)
MEDIA_SCANNER_BACKEND = (os.getenv("MEDIA_SCANNER_BACKEND") or "disabled").strip().lower()
MEDIA_SCANNER_WEBHOOK_URL = (os.getenv("MEDIA_SCANNER_WEBHOOK_URL") or "").strip()
MEDIA_REQUIRE_MALWARE_SCAN = parse_bool(os.getenv("MEDIA_REQUIRE_MALWARE_SCAN"), default=False)

# LiveKit Cloud Audio Calling Settings (Phase 08; audio-only; API key/secret strictly server-side)
LIVEKIT_URL = (os.getenv("LIVEKIT_URL") or "").strip().rstrip("/")
LIVEKIT_API_KEY = (os.getenv("LIVEKIT_API_KEY") or "").strip()
LIVEKIT_API_SECRET = (os.getenv("LIVEKIT_API_SECRET") or "").strip()
LIVEKIT_TOKEN_TTL_SECONDS = parse_int(os.getenv("LIVEKIT_TOKEN_TTL_SECONDS"), 90, minimum=30)
LIVEKIT_ROOM_TIMEOUT_SECONDS = parse_int(os.getenv("LIVEKIT_ROOM_TIMEOUT_SECONDS"), 60, minimum=15)
AUDIO_CALL_RING_TIMEOUT_SECONDS = parse_int(
    os.getenv("AUDIO_CALL_RING_TIMEOUT_SECONDS"), 35, minimum=10
)
AUDIO_CALL_CONNECT_TIMEOUT_SECONDS = parse_int(
    os.getenv("AUDIO_CALL_CONNECT_TIMEOUT_SECONDS"), 45, minimum=15
)
AUDIO_CALL_RECONNECT_WINDOW_SECONDS = parse_int(
    os.getenv("AUDIO_CALL_RECONNECT_WINDOW_SECONDS"), 30, minimum=10
)
AUDIO_CALL_STALE_ACTIVE_TIMEOUT_SECONDS = parse_int(
    os.getenv("AUDIO_CALL_STALE_ACTIVE_TIMEOUT_SECONDS"), 14400, minimum=300
)
GROUP_AUDIO_CALL_MAX_PARTICIPANTS = parse_int(
    os.getenv("GROUP_AUDIO_CALL_MAX_PARTICIPANTS"), 12, minimum=2
)

# Server-Side Phone HMAC Secret Pepper (never stored in DB or exposed in VITE_*)
PHONE_HMAC_SECRET = (os.getenv("PHONE_HMAC_SECRET") or "").encode("utf-8")

# Redis / WebSocket Settings
UPSTASH_REDIS_URL = (os.getenv("UPSTASH_REDIS_URL") or "").strip()
UPSTASH_REDIS_TOKEN = (os.getenv("UPSTASH_REDIS_TOKEN") or "").strip()
FRONTEND_BASE_URL = (os.getenv("FRONTEND_BASE_URL") or "http://localhost:5173").strip().rstrip("/")
WS_ALLOWED_ORIGINS = parse_csv(os.getenv("WS_ALLOWED_ORIGINS")) or (
    [FRONTEND_BASE_URL] if FRONTEND_BASE_URL else []
)
WS_TICKET_TTL_SECONDS = parse_int(os.getenv("WS_TICKET_TTL_SECONDS"), 30, minimum=5)

# CORS Policy
CORS_ALLOWED_ORIGINS = parse_csv(os.getenv("DJANGO_CORS_ALLOWED_ORIGINS")) or (
    [FRONTEND_BASE_URL] if FRONTEND_BASE_URL else []
)
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = False
CORS_ALLOW_HEADERS = [
    "accept",
    "authorization",
    "content-type",
    "x-client-device",
    "x-client-device-id",
    "x-client-platform",
]

# Django REST Framework Policy
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "apps.common.authentication.SupabaseJWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "apps.common.permissions.IsSupabaseAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "DEFAULT_PAGINATION_CLASS": "apps.common.pagination.SafePageNumberPagination",
    "PAGE_SIZE": 25,
    "EXCEPTION_HANDLER": "apps.common.exceptions.sanitized_exception_handler",
    "UNAUTHENTICATED_USER": None,
}


def build_postgres_database_config() -> dict[str, Any]:
    """Construct PostgreSQL connection configuration with Supavisor-safe pooling options."""
    host = (os.getenv("SUPABASE_DB_HOST") or "").strip()
    port = (os.getenv("SUPABASE_DB_PORT") or "6543").strip()
    name = (os.getenv("SUPABASE_DB_NAME") or "postgres").strip()
    user = (os.getenv("SUPABASE_DB_USER") or "").strip()
    password = os.getenv("SUPABASE_DB_PASSWORD") or ""
    sslmode = (os.getenv("SUPABASE_DB_SSLMODE") or "require").strip()
    transaction_pooling = parse_bool(
        os.getenv("SUPABASE_DB_TRANSACTION_POOLING"),
        default=(port == "6543"),
    )

    options: dict[str, Any] = {
        "sslmode": sslmode,
        "connect_timeout": 10,
    }
    if transaction_pooling:
        # Supavisor transaction pooling multiplexes transactions across connections;
        # psycopg3 prepared statements must be disabled to avoid cross-client collisions.
        options["prepare_threshold"] = None

    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "USER": user,
        "PASSWORD": password,
        "HOST": host,
        "PORT": port,
        "ATOMIC_REQUESTS": False,
        "CONN_MAX_AGE": 0 if transaction_pooling else 60,
        "CONN_HEALTH_CHECKS": True,
        "DISABLE_SERVER_SIDE_CURSORS": transaction_pooling,
        "OPTIONS": options,
    }


def build_redis_channel_layer_config(redis_url: str) -> dict[str, Any]:
    """Configure channels_redis RedisChannelLayer for Upstash TLS."""
    return {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [redis_url],
                "capacity": 1500,
                "expiry": 60,
            },
        }
    }


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "pii_scrub": {
            "()": "apps.common.logging.PiiRedactingFilter",
        },
    },
    "formatters": {
        "structured": {
            "()": "apps.common.logging.StructuredJsonFormatter",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["pii_scrub"],
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "apps": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
