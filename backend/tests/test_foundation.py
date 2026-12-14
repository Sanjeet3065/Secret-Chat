"""Backend foundation tests: startup checks, routing, env validation, DB pool, and /health/."""

from __future__ import annotations

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import DatabaseError
from django.urls import resolve

from config.env import validate_runtime_env
from config.settings.base import build_postgres_database_config


def test_django_system_check_passes(db: object) -> None:
    call_command("check")


def test_versioned_api_routes_resolve_cleanly() -> None:
    assert resolve("/api/v1/health/").url_name == "api-health"
    assert resolve("/api/v1/me/").url_name == "api-me-profile"
    assert resolve("/api/v1/me/status/").url_name == "api-me-status"
    assert resolve("/api/v1/me/privacy/").url_name == "api-me-privacy"
    assert resolve("/api/v1/me/devices/").url_name == "api-me-devices"
    assert resolve("/api/v1/me/sessions/").url_name == "api-me-sessions"
    assert resolve("/api/v1/ws/ticket/").url_name == "api-ws-ticket"


def test_production_env_validation_enforces_mandatory_secrets_and_tls() -> None:
    valid_prod_env = {
        "DJANGO_SECRET_KEY": "a" * 40,
        "DJANGO_DEBUG": "False",
        "DJANGO_ALLOWED_HOSTS": "api.example.com",
        "DJANGO_CORS_ALLOWED_ORIGINS": "https://app.example.com",
        "SUPABASE_URL": "https://demo-project.supabase.co",
        "SUPABASE_DB_HOST": "aws-0-us-east-1.pooler.supabase.com",
        "SUPABASE_DB_NAME": "postgres",
        "SUPABASE_DB_USER": "pmp_app_runtime.demo",
        "SUPABASE_DB_PASSWORD": "db-password-placeholder",
        "PHONE_HMAC_SECRET": "p" * 40,
        "UPSTASH_REDIS_URL": "rediss://default:token@demo.upstash.io:6379",
    }
    validate_runtime_env("production", valid_prod_env)

    # Wildcard CORS rejected
    bad_cors = {**valid_prod_env, "DJANGO_CORS_ALLOWED_ORIGINS": "*"}
    with pytest.raises(ImproperlyConfigured, match="CORS"):
        validate_runtime_env("production", bad_cors)

    # Debug enabled rejected
    bad_debug = {**valid_prod_env, "DJANGO_DEBUG": "True"}
    with pytest.raises(ImproperlyConfigured, match="DJANGO_DEBUG"):
        validate_runtime_env("production", bad_debug)

    # Non-TLS Redis rejected
    bad_redis = {**valid_prod_env, "UPSTASH_REDIS_URL": "redis://localhost:6379"}
    with pytest.raises(ImproperlyConfigured, match="rediss://"):
        validate_runtime_env("production", bad_redis)

    # Short HMAC pepper rejected
    bad_hmac = {**valid_prod_env, "PHONE_HMAC_SECRET": "short"}
    with pytest.raises(ImproperlyConfigured, match="PHONE_HMAC_SECRET"):
        validate_runtime_env("production", bad_hmac)


def test_supavisor_transaction_pool_config_disables_prepared_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPABASE_DB_HOST", "pooler.example.supabase.com")
    monkeypatch.setenv("SUPABASE_DB_PORT", "6543")
    monkeypatch.setenv("SUPABASE_DB_USER", "pmp_app_runtime")
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "test-secret")
    monkeypatch.setenv("SUPABASE_DB_TRANSACTION_POOLING", "True")

    cfg = build_postgres_database_config()
    assert cfg["ENGINE"] == "django.db.backends.postgresql"
    assert cfg["OPTIONS"]["sslmode"] == "require"
    assert cfg["OPTIONS"]["prepare_threshold"] is None
    assert cfg["DISABLE_SERVER_SIDE_CURSORS"] is True
    assert cfg["CONN_MAX_AGE"] == 0


def test_health_endpoint_returns_minimal_payload_and_503_on_db_error(
    api_client: object,
    db: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resp = api_client.get("/api/v1/health/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "privacy-messaging-backend"
    assert body["checks"]["database"] == "ok"
    assert "SECRET" not in str(body).upper()
    assert "PASSWORD" not in str(body).upper()

    def failing_cursor() -> object:
        raise DatabaseError("connection refused")

    with monkeypatch.context() as mp:
        mp.setattr("django.db.connection.cursor", failing_cursor)
        degraded = api_client.get("/api/v1/health/")
    assert degraded.status_code == 503
    assert degraded.json()["status"] == "degraded"
    assert degraded.json()["checks"]["database"] == "error"


def test_cors_preflight_allows_configured_origin_and_device_headers_without_wildcard(
    api_client: object,
) -> None:
    resp = api_client.options(
        "/api/v1/me/",
        HTTP_ORIGIN="http://localhost:5173",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS=(
            "authorization,content-type,x-client-device,x-client-platform"
        ),
    )
    assert resp.status_code == 200
    assert resp["Access-Control-Allow-Origin"] == "http://localhost:5173"
    allowed_headers = resp["Access-Control-Allow-Headers"].lower()
    assert "x-client-device" in allowed_headers
    assert "x-client-platform" in allowed_headers
    assert "authorization" in allowed_headers


def test_production_settings_render_health_exemption_and_hostname(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    import sys

    monkeypatch.setenv("DJANGO_SECRET_KEY", "s" * 40)
    monkeypatch.setenv("DJANGO_DEBUG", "False")
    monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", "api.example.com")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "secret-chat-backend.onrender.com")
    monkeypatch.setenv("DJANGO_CORS_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("SUPABASE_URL", "https://demo-project.supabase.co")
    monkeypatch.setenv("SUPABASE_DB_HOST", "aws-0-us-east-1.pooler.supabase.com")
    monkeypatch.setenv("SUPABASE_DB_NAME", "postgres")
    monkeypatch.setenv("SUPABASE_DB_USER", "pmp_app_runtime.demo")
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "db-password-placeholder")
    monkeypatch.setenv("PHONE_HMAC_SECRET", "p" * 40)
    monkeypatch.setenv("UPSTASH_REDIS_URL", "rediss://default:token@demo.upstash.io:6379")

    if "config.settings.production" in sys.modules:
        prod_settings = importlib.reload(sys.modules["config.settings.production"])
    else:
        prod_settings = importlib.import_module("config.settings.production")

    assert "secret-chat-backend.onrender.com" in prod_settings.ALLOWED_HOSTS
    assert prod_settings.SECURE_SSL_REDIRECT is True
    assert r"^api/v1/health/?$" in prod_settings.SECURE_REDIRECT_EXEMPT
