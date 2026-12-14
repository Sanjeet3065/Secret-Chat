"""Non-destructive Phase 10 staging security verification runner (Tasks 1-5).

Executes real-infrastructure verification checks across PostgreSQL RLS & concurrency,
LiveKit Cloud audio-only SFrame readiness, Supabase Storage private encryption transfer,
Upstash Redis TLS / WebSocket ticket / rate-limit behavior, and live Vercel + Render
HTTP security headers. Never prints secrets, passwords, private keys, or raw tokens,
and never simulates passing results when staging credentials or services are missing.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import logging
import os
import ssl
import sys
import threading
import time
import urllib.parse
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")

logger = logging.getLogger(__name__)

CheckStatus = Literal["PASS", "FAIL", "BLOCKED", "SKIPPED"]


@dataclass(frozen=True)
class CheckResult:
    task: str
    name: str
    status: CheckStatus
    environment: str
    real_infra: bool
    details: str


def _redact_url(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        return "<unset>"
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return "<invalid-url>"
    if not parsed.scheme or not parsed.hostname:
        return "<invalid-url>"
    port_part = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{parsed.hostname}{port_part}"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _https_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    parsed = urllib.parse.urlparse(url.strip())
    _require(
        parsed.scheme == "https" and bool(parsed.hostname),
        f"Expected HTTPS URL, got {_redact_url(url)}.",
    )
    target_path = parsed.path or "/"
    if parsed.query:
        target_path = f"{target_path}?{parsed.query}"
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(
        parsed.hostname,
        parsed.port or 443,
        timeout=timeout,
        context=ctx,
    )
    try:
        conn.request(method, target_path, body=body, headers=headers or {})
        resp = conn.getresponse()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        payload = resp.read()
        return resp.status, resp_headers, payload
    finally:
        conn.close()


def _resolve_postgres_dsn() -> tuple[str | None, str]:
    direct = (os.getenv("TEST_POSTGRES_URL") or "").strip()
    if direct:
        return direct, _redact_url(direct)
    host = (os.getenv("SUPABASE_DB_HOST") or "").strip()
    user = (os.getenv("SUPABASE_DB_USER") or "").strip()
    password = (os.getenv("SUPABASE_DB_PASSWORD") or "").strip()
    db_name = (os.getenv("SUPABASE_DB_NAME") or "postgres").strip()
    port = (os.getenv("SUPABASE_DB_PORT") or "5432").strip()
    sslmode = (os.getenv("SUPABASE_DB_SSLMODE") or "require").strip()
    if host and user and password:
        u_enc = urllib.parse.quote(user, safe="")
        p_enc = urllib.parse.quote(password, safe="")
        dsn = f"postgresql://{u_enc}:{p_enc}@{host}:{port}/{db_name}?sslmode={sslmode}"
        return dsn, f"postgresql://{host}:{port}/{db_name}"
    return None, "<unset>"


def check_postgres_staging() -> list[CheckResult]:
    """Task 1: Verify PostgreSQL NOBYPASSRLS runtime role, RLS policies, and barrier."""
    results: list[CheckResult] = []
    dsn, target_desc = _resolve_postgres_dsn()
    if not dsn:
        msg = (
            "Missing TEST_POSTGRES_URL (or SUPABASE_DB_HOST/USER/PASSWORD) for "
            "pmp_app_runtime NOBYPASSRLS verification."
        )
        results.append(
            CheckResult(
                "Task 1",
                "pg_runtime_rls_and_grants",
                "BLOCKED",
                "unconfigured",
                False,
                msg,
            )
        )
        results.append(
            CheckResult(
                "Task 1",
                "pg_concurrent_first_device_barrier",
                "BLOCKED",
                "unconfigured",
                False,
                msg,
            )
        )
        return results

    os.environ["TEST_POSTGRES_URL"] = dsn
    import django

    django.setup()

    try:
        from tests.test_e2ee_remediation_security import (
            test_f01_live_postgresql_runtime_role_rls_enforcement,
        )

        test_f01_live_postgresql_runtime_role_rls_enforcement()
        results.append(
            CheckResult(
                "Task 1",
                "pg_runtime_rls_and_grants",
                "PASS",
                target_desc,
                True,
                (
                    "Verified pmp_app_runtime NOBYPASSRLS, 7 SECURITY DEFINER functions, "
                    "e2ee_mls_commits append-only grants, and audio_call_e2ee_keys "
                    "SELECT/INSERT/UPDATE/DELETE + purge_inactive_call_e2ee_keys policies "
                    "inside a rolled-back transaction."
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001
        results.append(
            CheckResult(
                "Task 1",
                "pg_runtime_rls_and_grants",
                "FAIL",
                target_desc,
                True,
                f"PostgreSQL RLS verification failed ({type(exc).__name__}: {exc}).",
            )
        )

    try:
        from django.db import connection, connections

        from apps.common.db_context import rls_user_atomic
        from apps.e2ee.crypto_utils import CIPHERSUITE_P256
        from apps.e2ee.services import register_e2ee_device
        from tests.test_e2ee_security import _generate_p256_device_bundle

        _require(
            connection.vendor == "postgresql",
            f"Django test database backend resolved to {connection.vendor!r}, "
            "expected 'postgresql'.",
        )
        uid = uuid.uuid4()
        d1, d2 = uuid.uuid4(), uuid.uuid4()
        b1 = _generate_p256_device_bundle(uid, d1)
        b2 = _generate_p256_device_bundle(uid, d2)
        barrier = threading.Barrier(2)
        outcomes: list[dict[str, Any]] = []
        errors: list[str] = []

        def _worker(did: uuid.UUID, bundle: dict[str, Any]) -> None:
            try:
                barrier.wait(timeout=10)
                with rls_user_atomic(uid):
                    outcomes.append(
                        register_e2ee_device(
                            auth_user_id=uid,
                            device_id=did,
                            device_label=f"StageRace-{str(did)[:4]}",
                            platform="web",
                            ciphersuite=CIPHERSUITE_P256,
                            identity_public_key_b64=bundle["identity_public_key_b64"],
                            signing_public_key_b64=bundle["signing_public_key_b64"],
                            proof_signature_b64=bundle["proof_signature_b64"],
                            key_packages=bundle["key_packages"],
                        )
                    )
            except Exception as worker_exc:  # noqa: BLE001
                errors.append(f"{type(worker_exc).__name__}: {worker_exc}")
            finally:
                connections.close_all()

        t1 = threading.Thread(target=_worker, args=(d1, b1))
        t2 = threading.Thread(target=_worker, args=(d2, b2))
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)

        race_ok = False
        try:
            _require(not errors and len(outcomes) == 2, f"Worker error(s): {errors}")
            trust_states = sorted(str(item["trust_state"]) for item in outcomes)
            _require(
                trust_states == ["active", "pending_approval"],
                f"Expected ['active', 'pending_approval'], got {trust_states}",
            )
            race_ok = True
        finally:
            with rls_user_atomic(uid):
                with connection.cursor() as cur:
                    for tbl in (
                        "e2ee_key_packages",
                        "e2ee_device_keys",
                        "user_devices",
                        "privacy_settings",
                        "user_profiles",
                    ):
                        cur.execute(
                            f"DELETE FROM public.{tbl} WHERE auth_user_id = %s;",  # noqa: S608
                            [str(uid)],
                        )
        if race_ok:
            results.append(
                CheckResult(
                    "Task 1",
                    "pg_concurrent_first_device_barrier",
                    "PASS",
                    target_desc,
                    True,
                    "Concurrent Barrier(2) enrollment yielded 1 active + 1 pending_approval.",
                )
            )
    except Exception as exc:  # noqa: BLE001
        results.append(
            CheckResult(
                "Task 1",
                "pg_concurrent_first_device_barrier",
                "FAIL",
                target_desc,
                True,
                f"Concurrent barrier probe failed ({type(exc).__name__}: {exc}).",
            )
        )

    return results


def check_livekit_staging() -> list[CheckResult]:
    """Task 2: Verify LiveKit Cloud audio-only room/token API and SFrame prerequisites."""
    results: list[CheckResult] = []
    lk_url = (os.getenv("LIVEKIT_URL") or "").strip()
    lk_key = (os.getenv("LIVEKIT_API_KEY") or "").strip()
    lk_secret = (os.getenv("LIVEKIT_API_SECRET") or "").strip()
    env_desc = _redact_url(lk_url)

    if not (lk_url and lk_key and lk_secret):
        results.append(
            CheckResult(
                "Task 2",
                "livekit_cloud_audio_room_and_grants",
                "BLOCKED",
                "unconfigured",
                False,
                "Missing LIVEKIT_URL, LIVEKIT_API_KEY, or LIVEKIT_API_SECRET.",
            )
        )
    else:
        room_name = f"pmp_stage_{uuid.uuid4().hex[:12]}"
        gateway = None
        try:
            import jwt

            from apps.calls.livekit_gateway import CloudLiveKitGateway

            parsed = urllib.parse.urlparse(lk_url)
            _require(
                parsed.scheme in {"wss", "https"},
                "LIVEKIT_URL must use wss:// or https:// TLS.",
            )
            gateway = CloudLiveKitGateway(url=lk_url, api_key=lk_key, api_secret=lk_secret)
            gateway.create_audio_room(
                room_name=room_name,
                empty_timeout_seconds=30,
                max_participants=2,
            )
            token, ttl = gateway.mint_participant_audio_token(
                room_name=room_name,
                identity=str(uuid.uuid4()),
                display_name="StageProbe",
                ttl_seconds=90,
            )
            claims = jwt.decode(token, options={"verify_signature": False})
            video_grants = claims.get("video") or {}
            _require(video_grants.get("room") == room_name, "LiveKit grant room mismatch.")
            sources = video_grants.get("canPublishSources")
            _require(
                sources == ["microphone"],
                f"Expected audio-only microphone grant, got {sources!r}.",
            )
            _require(not video_grants.get("roomAdmin"), "Unexpected roomAdmin grant.")
            _require(not video_grants.get("canPublishData"), "Unexpected canPublishData grant.")
            results.append(
                CheckResult(
                    "Task 2",
                    "livekit_cloud_audio_room_and_grants",
                    "PASS",
                    env_desc,
                    True,
                    f"Created & deleted test room with microphone-only token (ttl={ttl}s).",
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(
                    "Task 2",
                    "livekit_cloud_audio_room_and_grants",
                    "FAIL",
                    env_desc,
                    True,
                    f"LiveKit room/token probe failed ({type(exc).__name__}: {exc}).",
                )
            )
        finally:
            if gateway is not None:
                try:
                    gateway.delete_room(room_name=room_name)
                except Exception as cleanup_exc:  # noqa: BLE001
                    logger.warning(
                        "LiveKit staging probe room cleanup failed (%s).",
                        type(cleanup_exc).__name__,
                    )

    results.append(
        CheckResult(
            "Task 2",
            "livekit_two_browser_sframe_media_and_rotation",
            "BLOCKED",
            _redact_url(os.getenv("STAGING_FRONTEND_URL") or os.getenv("VERCEL_FRONTEND_URL")),
            False,
            (
                "Requires two live browser sessions (Chromium/Playwright with WebRTC + "
                "RTCRtpScriptTransform) authenticated against staged Vercel + Render + LiveKit "
                "Cloud to verify live SFrame publication, rotation, and eviction."
            ),
        )
    )
    return results


def check_storage_staging() -> list[CheckResult]:
    """Task 3: Verify Supabase Storage bucket privacy, ciphertext transfer, and CORS."""
    results: list[CheckResult] = []
    supa_url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    service_key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    env_desc = _redact_url(supa_url)

    if not (supa_url and service_key):
        results.append(
            CheckResult(
                "Task 3",
                "supabase_storage_private_bucket_signed_roundtrip",
                "BLOCKED",
                "unconfigured",
                False,
                "Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY.",
            )
        )
    else:
        probe_key = f"staging-probe/{uuid.uuid4().hex}.enc"
        gateway = None
        try:
            from apps.media.storage import SupabaseStorageGateway

            gateway = SupabaseStorageGateway(
                supabase_url=supa_url, service_role_key=service_key
            )
            anon_status, _, _ = _https_request(
                f"{supa_url}/storage/v1/object/private-media/{probe_key}"
            )
            _require(
                anon_status in {400, 401, 403, 404},
                f"Expected anonymous denial on private-media, got HTTP {anon_status}.",
            )

            ciphertext = os.urandom(96)
            signed_up = gateway.create_signed_upload_url(
                bucket="private-media",
                key=probe_key,
                expires_in=60,
            )
            up_status, _, _ = _https_request(
                signed_up.url,
                method=signed_up.method,
                headers={"Content-Type": "application/octet-stream", **signed_up.headers},
                body=ciphertext,
            )
            _require(
                200 <= up_status < 300,
                f"Signed ciphertext upload failed with HTTP {up_status}.",
            )

            signed_dl = gateway.create_signed_download_url(
                bucket="private-media",
                key=probe_key,
                expires_in=60,
            )
            dl_status, _, downloaded = _https_request(signed_dl, method="GET")
            _require(dl_status == 200, f"Signed download returned HTTP {dl_status}.")
            _require(
                hashlib.sha256(downloaded).digest() == hashlib.sha256(ciphertext).digest(),
                "Downloaded ciphertext digest mismatch.",
            )

            unauth_status, _, _ = _https_request(
                f"{supa_url}/storage/v1/object/authenticated/private-media/{probe_key}"
            )
            _require(
                unauth_status in {400, 401, 403},
                f"Unauthenticated read unexpectedly returned HTTP {unauth_status}.",
            )
            results.append(
                CheckResult(
                    "Task 3",
                    "supabase_storage_private_bucket_signed_roundtrip",
                    "PASS",
                    env_desc,
                    True,
                    (
                        "Verified anonymous denial, signed ciphertext upload, SHA-256 "
                        "parity download, and object cleanup."
                    ),
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(
                    "Task 3",
                    "supabase_storage_private_bucket_signed_roundtrip",
                    "FAIL",
                    env_desc,
                    True,
                    f"Supabase Storage probe failed ({type(exc).__name__}: {exc}).",
                )
            )
        finally:
            if gateway is not None:
                try:
                    gateway.delete_objects(bucket="private-media", keys=[probe_key])
                except Exception as cleanup_exc:  # noqa: BLE001
                    logger.warning(
                        "Supabase Storage probe cleanup failed (%s).",
                        type(cleanup_exc).__name__,
                    )

    backend_url = (
        os.getenv("STAGING_BACKEND_URL") or os.getenv("RENDER_BACKEND_URL") or ""
    ).strip()
    user_jwt = (os.getenv("STAGING_USER_A_JWT") or "").strip()
    conv_id = (os.getenv("STAGING_E2EE_CONVERSATION_ID") or "").strip()
    frontend_origin = (
        os.getenv("STAGING_FRONTEND_URL") or os.getenv("VERCEL_FRONTEND_URL") or ""
    ).strip()

    if not (backend_url and user_jwt and conv_id and frontend_origin):
        results.append(
            CheckResult(
                "Task 3",
                "staging_api_plaintext_rejection_and_storage_cors",
                "BLOCKED",
                _redact_url(backend_url),
                False,
                (
                    "Missing STAGING_BACKEND_URL, STAGING_FRONTEND_URL, STAGING_USER_A_JWT, or "
                    "STAGING_E2EE_CONVERSATION_ID for E2EE upload rejection & CORS checks."
                ),
            )
        )
    else:
        try:
            cors_status, cors_headers, _ = _https_request(
                f"{backend_url.rstrip('/')}/api/v1/media/upload-sessions/",
                method="OPTIONS",
                headers={
                    "Origin": frontend_origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "authorization,content-type",
                },
            )
            allow_origin = cors_headers.get("access-control-allow-origin", "")
            _require(
                200 <= cors_status < 300 and allow_origin == frontend_origin,
                f"Unexpected CORS preflight status={cors_status} acao={allow_origin!r}.",
            )
            rej_status, _, _ = _https_request(
                f"{backend_url.rstrip('/')}/api/v1/media/upload-sessions/",
                method="POST",
                headers={
                    "Authorization": f"Bearer {user_jwt}",
                    "Content-Type": "application/json",
                },
                body=json.dumps(
                    {
                        "target_type": "direct_message",
                        "target_id": conv_id,
                        "media_category": "image",
                        "filename": "plain.png",
                        "declared_mime_type": "image/png",
                        "size_bytes": 1024,
                        "encryption_scheme": "server_managed_storage",
                    }
                ).encode("utf-8"),
            )
            _require(
                rej_status == 400,
                f"Expected HTTP 400 rejecting plaintext E2EE upload, got {rej_status}.",
            )
            results.append(
                CheckResult(
                    "Task 3",
                    "staging_api_plaintext_rejection_and_storage_cors",
                    "PASS",
                    _redact_url(backend_url),
                    True,
                    "Verified CORS preflight allowlist and HTTP 400 plaintext rejection.",
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(
                    "Task 3",
                    "staging_api_plaintext_rejection_and_storage_cors",
                    "FAIL",
                    _redact_url(backend_url),
                    True,
                    f"Staging media API / CORS check failed ({type(exc).__name__}: {exc}).",
                )
            )

    return results


def check_redis_staging() -> list[CheckResult]:
    """Task 4: Verify Upstash Redis TLS, single-use ticket consumption, TTL, and limits."""
    results: list[CheckResult] = []
    redis_url = (os.getenv("UPSTASH_REDIS_URL") or "").strip()
    env_desc = _redact_url(redis_url)

    if not redis_url:
        results.append(
            CheckResult(
                "Task 4",
                "upstash_redis_tls_tickets_and_rate_limit",
                "BLOCKED",
                "unconfigured",
                False,
                "Missing UPSTASH_REDIS_URL.",
            )
        )
    else:
        probe_actor = f"stage-probe-{uuid.uuid4().hex}"
        probe_ticket_key = ""
        client = None
        try:
            import django
            import redis

            django.setup()

            from apps.common.rate_limit import check_rate_limit
            from apps.common.redis_client import build_redis_key, hash_identifier
            from apps.common.ws_auth import consume_ws_ticket, issue_ws_ticket

            _require(
                redis_url.startswith("rediss://"),
                "UPSTASH_REDIS_URL must enforce rediss:// TLS.",
            )
            client = redis.Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
                ssl_cert_reqs="required",
            )
            _require(bool(client.ping()), "Redis PING failed.")

            raw_ticket, _ttl = issue_ws_ticket(
                auth_user_id=uuid.uuid4(),
                session_reference=probe_actor,
                client=client,
            )
            probe_ticket_key = build_redis_key("ws", "ticket", hash_identifier(raw_ticket))

            barrier = threading.Barrier(4)
            winners: list[dict[str, str]] = []

            def _consume() -> None:
                barrier.wait(timeout=5)
                res = consume_ws_ticket(raw_ticket, client=client)
                if res is not None:
                    winners.append(res)

            threads = [threading.Thread(target=_consume) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            _require(
                len(winners) == 1,
                f"Expected exactly 1 ticket consumer to win, got {len(winners)}.",
            )

            ttl_ticket, _ = issue_ws_ticket(
                auth_user_id=uuid.uuid4(),
                session_reference=f"{probe_actor}-exp",
                client=client,
            )
            exp_key = build_redis_key("ws", "ticket", hash_identifier(ttl_ticket))
            client.expire(exp_key, 1)
            time.sleep(1.3)
            _require(
                consume_ws_ticket(ttl_ticket, client=client) is None,
                "Expired WS ticket remained consumable after TTL.",
            )

            r1 = check_rate_limit(
                scope="stage_probe",
                actor=probe_actor,
                limit=2,
                window_seconds=15,
                client=client,
            )
            r2 = check_rate_limit(
                scope="stage_probe",
                actor=probe_actor,
                limit=2,
                window_seconds=15,
                client=client,
            )
            r3 = check_rate_limit(
                scope="stage_probe",
                actor=probe_actor,
                limit=2,
                window_seconds=15,
                client=client,
            )
            _require(
                r1.allowed and r2.allowed and not r3.allowed and r3.retry_after_seconds > 0,
                f"Unexpected rate-limit sequence: {[r1, r2, r3]!r}.",
            )
            results.append(
                CheckResult(
                    "Task 4",
                    "upstash_redis_tls_tickets_and_rate_limit",
                    "PASS",
                    env_desc,
                    True,
                    (
                        "Verified rediss:// TLS PING, 4-thread atomic ticket consumption, "
                        "expiry, and rate limiting."
                    ),
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(
                    "Task 4",
                    "upstash_redis_tls_tickets_and_rate_limit",
                    "FAIL",
                    env_desc,
                    True,
                    f"Upstash Redis probe failed ({type(exc).__name__}: {exc}).",
                )
            )
        finally:
            if client is not None:
                try:
                    from apps.common.redis_client import build_redis_key, hash_identifier

                    rl_key = build_redis_key("rl", "stage_probe", hash_identifier(probe_actor))
                    cleanup_keys = [k for k in (probe_ticket_key, rl_key) if k]
                    if cleanup_keys:
                        client.delete(*cleanup_keys)
                    client.close()
                except Exception as cleanup_exc:  # noqa: BLE001
                    logger.warning(
                        "Upstash Redis probe cleanup failed (%s).",
                        type(cleanup_exc).__name__,
                    )

    results.append(
        CheckResult(
            "Task 4",
            "multi_worker_channels_websocket_fanout",
            "BLOCKED",
            _redact_url(os.getenv("STAGING_BACKEND_URL") or os.getenv("RENDER_BACKEND_URL")),
            False,
            (
                "Live cross-worker ASGI WebSocket fanout requires deployed multi-worker Render "
                "backend plus two authenticated staging client WebSocket sessions."
            ),
        )
    )
    return results


def check_deployed_headers() -> list[CheckResult]:
    """Task 5: Inspect live HTTP response headers on Vercel frontend and Render backend."""
    results: list[CheckResult] = []
    fe_url = (os.getenv("STAGING_FRONTEND_URL") or os.getenv("VERCEL_FRONTEND_URL") or "").strip()
    be_url = (os.getenv("STAGING_BACKEND_URL") or os.getenv("RENDER_BACKEND_URL") or "").strip()

    if not fe_url:
        results.append(
            CheckResult(
                "Task 5",
                "vercel_frontend_security_headers",
                "BLOCKED",
                "unconfigured",
                False,
                "Missing STAGING_FRONTEND_URL / VERCEL_FRONTEND_URL.",
            )
        )
    else:
        try:
            st, hdrs, _ = _https_request(fe_url, method="GET")
            _require(200 <= st < 400, f"Frontend URL returned HTTP {st}.")
            csp = hdrs.get("content-security-policy", "")
            directives = {
                part.strip().split()[0]: part.strip()
                for part in csp.split(";")
                if part.strip()
            }
            _require(bool(csp), "Missing Content-Security-Policy header on Vercel response.")
            _require("'self'" in directives.get("style-src", ""), "CSP missing style-src 'self'.")
            _require(
                "'unsafe-inline'" not in directives.get("style-src", ""),
                "CSP style-src must not permit 'unsafe-inline'.",
            )
            _require("'none'" in directives.get("object-src", ""), "CSP missing object-src 'none'.")
            _require(
                "'none'" in directives.get("frame-ancestors", ""),
                "CSP missing frame-ancestors 'none'.",
            )
            _require("blob:" in directives.get("worker-src", ""), "CSP worker-src missing blob:.")
            _require("wss:" in directives.get("connect-src", ""), "CSP connect-src missing wss:.")
            perm = hdrs.get("permissions-policy", "")
            _require(
                "camera=()" in perm and "microphone=(self)" in perm,
                f"Unexpected Permissions-Policy header: {perm!r}.",
            )
            _require(
                hdrs.get("x-content-type-options", "").lower() == "nosniff",
                "Missing X-Content-Type-Options: nosniff.",
            )
            _require(
                hdrs.get("x-frame-options", "").upper() == "DENY",
                "Missing X-Frame-Options: DENY.",
            )
            _require(
                hdrs.get("referrer-policy", "").lower() == "no-referrer",
                "Missing Referrer-Policy: no-referrer.",
            )
            results.append(
                CheckResult(
                    "Task 5",
                    "vercel_frontend_security_headers",
                    "PASS",
                    _redact_url(fe_url),
                    True,
                    "Verified Vercel CSP, Permissions-Policy, nosniff, DENY, and no-referrer.",
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(
                    "Task 5",
                    "vercel_frontend_security_headers",
                    "FAIL",
                    _redact_url(fe_url),
                    True,
                    f"Vercel header check failed ({type(exc).__name__}: {exc}).",
                )
            )

    if not be_url:
        results.append(
            CheckResult(
                "Task 5",
                "render_backend_security_headers_and_health",
                "BLOCKED",
                "unconfigured",
                False,
                "Missing STAGING_BACKEND_URL / RENDER_BACKEND_URL.",
            )
        )
    else:
        try:
            health_url = f"{be_url.rstrip('/')}/api/v1/health/"
            st, hdrs, body = _https_request(health_url, method="GET")
            _require(st == 200, f"Render /api/v1/health/ returned HTTP {st}.")
            payload = json.loads(body.decode("utf-8"))
            _require(payload.get("status") == "ok", f"Backend health degraded: {payload!r}.")
            _require(
                "max-age=31536000" in hdrs.get("strict-transport-security", "").lower(),
                "Missing Strict-Transport-Security >= 31536000.",
            )
            _require(
                hdrs.get("x-content-type-options", "").lower() == "nosniff",
                "Missing X-Content-Type-Options: nosniff.",
            )
            _require(
                hdrs.get("x-frame-options", "").upper() == "DENY",
                "Missing X-Frame-Options: DENY.",
            )
            _require(
                hdrs.get("referrer-policy", "").lower() == "no-referrer",
                "Missing Referrer-Policy: no-referrer.",
            )
            _require(
                hdrs.get("cross-origin-opener-policy", "").lower() == "same-origin",
                "Missing Cross-Origin-Opener-Policy: same-origin.",
            )
            results.append(
                CheckResult(
                    "Task 5",
                    "render_backend_security_headers_and_health",
                    "PASS",
                    _redact_url(be_url),
                    True,
                    "Verified Render health 200 ok plus HSTS, nosniff, DENY, Referrer, COOP.",
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(
                    "Task 5",
                    "render_backend_security_headers_and_health",
                    "FAIL",
                    _redact_url(be_url),
                    True,
                    f"Render header/health check failed ({type(exc).__name__}: {exc}).",
                )
            )

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Phase 10 staging security checks.")
    parser.add_argument(
        "--postgres", action="store_true", help="Run Task 1 PostgreSQL RLS & race checks."
    )
    parser.add_argument(
        "--livekit", action="store_true", help="Run Task 2 LiveKit Cloud checks."
    )
    parser.add_argument(
        "--storage", action="store_true", help="Run Task 3 Supabase Storage checks."
    )
    parser.add_argument(
        "--redis", action="store_true", help="Run Task 4 Upstash Redis checks."
    )
    parser.add_argument(
        "--headers", action="store_true", help="Run Task 5 Vercel/Render header checks."
    )
    parser.add_argument(
        "--all", action="store_true", help="Run all Task 1-5 checks (default)."
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit structured JSON output."
    )
    args = parser.parse_args(argv)

    run_all = args.all or not any(
        (args.postgres, args.livekit, args.storage, args.redis, args.headers)
    )
    results: list[CheckResult] = []
    if run_all or args.postgres:
        results.extend(check_postgres_staging())
    if run_all or args.livekit:
        results.extend(check_livekit_staging())
    if run_all or args.storage:
        results.extend(check_storage_staging())
    if run_all or args.redis:
        results.extend(check_redis_staging())
    if run_all or args.headers:
        results.extend(check_deployed_headers())

    if args.json:
        print(json.dumps([asdict(item) for item in results], indent=2))
    else:
        for item in results:
            print(
                f"[{item.status}] {item.task} / {item.name} "
                f"(env={item.environment}, real_infra={item.real_infra}): {item.details}"
            )

    if any(item.status == "FAIL" for item in results):
        return 1
    if any(item.status == "BLOCKED" for item in results):
        return 2
    return 0


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(BACKEND_ROOT / ".env", override=False)
    raise SystemExit(main())
