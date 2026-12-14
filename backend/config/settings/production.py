"""Hardened Render production Django settings."""

from __future__ import annotations

import os

from config.env import parse_csv, validate_runtime_env
from config.settings.base import *  # noqa: F401, F403
from config.settings.base import (  # noqa: F401, F403
    UPSTASH_REDIS_URL,
    build_postgres_database_config,
    build_redis_channel_layer_config,
)

validate_runtime_env("production", os.environ)

DEBUG = False
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"].strip()
ALLOWED_HOSTS = parse_csv(os.environ["DJANGO_ALLOWED_HOSTS"])

DATABASES = {
    "default": build_postgres_database_config(),
}

CHANNEL_LAYERS = build_redis_channel_layer_config(UPSTASH_REDIS_URL)
REQUIRE_REDIS_TLS = True
RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = False
RATE_LIMIT_FAIL_OPEN_ON_ERROR = False

# Strict HTTPS / Reverse-Proxy Security Hardening (Render TLS termination)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "no-referrer"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
