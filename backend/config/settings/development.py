"""Local development Django settings."""

from __future__ import annotations

import os
import secrets

from config.env import parse_bool, parse_csv, validate_runtime_env
from config.settings.base import *  # noqa: F401, F403
from config.settings.base import (  # noqa: F401, F403
    BASE_DIR,
    UPSTASH_REDIS_URL,
    build_postgres_database_config,
    build_redis_channel_layer_config,
)

validate_runtime_env("development", os.environ)

DEBUG = parse_bool(os.getenv("DJANGO_DEBUG"), default=False)
SECRET_KEY = (os.getenv("DJANGO_SECRET_KEY") or "").strip() or secrets.token_urlsafe(48)

ALLOWED_HOSTS = parse_csv(os.getenv("DJANGO_ALLOWED_HOSTS")) or ["127.0.0.1", "localhost"]

if (os.getenv("SUPABASE_DB_HOST") or "").strip():
    DATABASES = {"default": build_postgres_database_config()}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.dev.sqlite3",
        }
    }

if UPSTASH_REDIS_URL:
    CHANNEL_LAYERS = build_redis_channel_layer_config(UPSTASH_REDIS_URL)
else:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        }
    }

RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = True
RATE_LIMIT_FAIL_OPEN_ON_ERROR = False
