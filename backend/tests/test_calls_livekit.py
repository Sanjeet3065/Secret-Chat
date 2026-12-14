"""Phase 08 tests: 1:1 audio calling lifecycle, LiveKit security, RLS, WS signaling & webhooks."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import json
import re
import time
import uuid
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

import jwt
import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.services import ensure_user_records
from apps.calls.admin import AudioCallAdmin
from apps.calls.livekit_gateway import InMemoryLiveKitGateway, override_livekit_gateway
from apps.calls.models import AudioCall, AudioCallEvent, AudioCallParticipant
from apps.common.db_context import rls_user_atomic
from apps.common.logging import scrub_sensitive_text
from apps.contacts.models import UserBlock
from apps.messaging.services import authorize_direct_conversation, create_or_get_direct_conversation
from config.asgi import application

E164_REGEX = re.compile(r"\+[1-9]\d{6,14}")
calls_rls_migration = importlib.import_module(
    "apps.calls.migrations.0002_enable_calls_postgresql_rls"
)


def _setup_active_user(user_id: uuid.UUID, display_name: str) -> None:
    with rls_user_atomic(user_id, allow_identity_mapping=True):
        prof, _ = ensure_user_records(auth_user_id=user_id)
        prof.display_name = display_name
        prof.save(update_fields=["display_name"])


def _seed_call_users() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    uid_c = uuid.uuid4()
    _setup_active_user(uid_a, "Aarav Sharma")
    _setup_active_user(uid_b, "Meera Patel")
    _setup_active_user(uid_c, "Rohan Verma")

    with rls_user_atomic(uid_a):
        authorize_direct_conversation(user_a=uid_a, user_b=uid_b, granted_by=uid_a)
        conv, _ = create_or_get_direct_conversation(
            actor_auth_user_id=uid_a,
            recipient_auth_user_id=uid_b,
        )
    return uid_a, uid_b, uid_c, str(conv.id)


def _sign_webhook_header(gw: InMemoryLiveKitGateway, raw_body: str) -> str:
    body_sha = base64.b64encode(hashlib.sha256(raw_body.encode("utf-8")).digest()).decode("ascii")
    return jwt.encode(
        {
            "iss": gw.api_key,
            "sha256": body_sha,
            "iat": int(time.time()),
            "exp": int(time.time()) + 120,
        },
        gw.api_secret,
        algorithm="HS256",
    )


def test_calls_rls_and_least_privilege_sql() -> None:
    sql = calls_rls_migration.CALLS_RLS_FORWARD_SQL
    for tbl in ("audio_calls", "call_participants", "call_events"):
        assert tbl in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "REVOKE ALL ON TABLE public.%I FROM anon" in sql
    assert "REVOKE ALL ON TABLE public.%I FROM authenticated" in sql
    assert "CREATE POLICY rls_call_events_select ON public.call_events" in sql
    assert "CREATE POLICY rls_call_events_insert ON public.call_events" in sql
    assert "rls_call_events_update" not in sql
    assert "rls_call_events_delete" not in sql

    grants_sql = Path("scripts/postgres_least_privilege_role.sql").read_text(encoding="utf-8")
    assert "public.audio_calls," in grants_sql
    assert "public.call_participants\nTO pmp_app_runtime;" in grants_sql
    assert "public.call_events\nTO pmp_app_runtime;" in grants_sql

    # Admin redacts sensitive room names and raw user IDs
    assert set(AudioCallAdmin.exclude) >= {
        "livekit_room_name",
        "caller_auth_user_id",
        "callee_auth_user_id",
    }


@pytest.mark.django_db
def test_call_initiation_token_security_busy_and_auth(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    settings: object,
) -> None:
    uid_a, uid_b, uid_c, conv_id = _seed_call_users()
    with rls_user_atomic(uid_a):
        authorize_direct_conversation(user_a=uid_a, user_b=uid_c, granted_by=uid_a)
        conv_ac, _ = create_or_get_direct_conversation(
            actor_auth_user_id=uid_a,
            recipient_auth_user_id=uid_c,
        )

    tok_a = jwt_keys["mint_token"](sub=str(uid_a), phone="+14155551101")
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), phone="+14155551102")
    tok_c = jwt_keys["mint_token"](sub=str(uid_c), phone="+14155551103")

    # Unauthenticated calls fail closed
    assert (
        api_client.post(
            "/api/v1/calls/", {"conversation_id": conv_id}, format="json"
        ).status_code
        == 401
    )
    assert api_client.get("/api/v1/calls/active/").status_code == 401
    assert api_client.get("/api/v1/calls/history/").status_code == 401

    # Unconfigured LiveKit credentials fail closed with 503
    settings.LIVEKIT_URL = ""
    settings.LIVEKIT_API_KEY = ""
    settings.LIVEKIT_API_SECRET = ""
    unconf = api_client.post(
        "/api/v1/calls/",
        {"conversation_id": conv_id},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert unconf.status_code == 503

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        # Outsider C cannot start call in A-B conversation
        outsider = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_c}",
        )
        assert outsider.status_code == 403

        # Happy initiation with client_call_id idempotency
        res1 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id, "client_call_id": "call-req-1"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert res1.status_code == 201
        body1 = res1.json()
        call_id = body1["call"]["id"]
        assert body1["call"]["status"] == "ringing"
        assert body1["call"]["call_scope"] == "individual"
        assert body1["call"]["media_mode"] == "audio_only"
        assert body1["call"]["peer_display_name"] == "Meera Patel"
        assert body1["call"]["direction"] == "outgoing"
        assert "livekit_room_name" not in json.dumps(body1["call"])
        assert E164_REGEX.search(json.dumps(body1)) is None

        # Verify actual LiveKit room provisioning & JWT strict audio-only claims
        call_row = AudioCall.objects.get(id=call_id)
        assert call_row.livekit_room_name.startswith("pmp-c-")
        assert gw.rooms[call_row.livekit_room_name]["max_participants"] == 2

        lk_creds = body1["livekit"]
        assert lk_creds["url"] == gw.ws_url
        assert lk_creds["expires_in"] == 90
        decoded = jwt.decode(
            lk_creds["token"],
            gw.api_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        caller_part = AudioCallParticipant.objects.get(call=call_row, auth_user_id=uid_a)
        assert decoded["sub"] == str(caller_part.livekit_identity)
        assert str(uid_a) not in decoded["sub"]
        assert decoded["name"] == "Aarav Sharma"
        assert decoded.get("metadata", "") == ""
        assert int(decoded["exp"]) - int(decoded["nbf"]) == 90
        video_grant = decoded["video"]
        assert video_grant["roomJoin"] is True
        assert video_grant["room"] == call_row.livekit_room_name
        assert video_grant["roomCreate"] is False
        assert video_grant["roomList"] is False
        assert video_grant["roomRecord"] is False
        assert video_grant["roomAdmin"] is False
        assert video_grant["canPublishData"] is False
        assert video_grant["canPublishSources"] == ["microphone"]

        # Idempotent retry reuses same call row without duplicate call
        res_retry = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id, "client_call_id": "call-req-1"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert res_retry.status_code == 200
        assert res_retry.json()["call"]["id"] == call_id
        assert AudioCall.objects.count() == 1

        # Callee cannot fetch LiveKit room token before accepting call
        pre_tok = api_client.post(
            f"/api/v1/calls/{call_id}/token/",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert pre_tok.status_code == 403

        # Busy conflict: A cannot initiate another call while ringing
        busy_a = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": str(conv_ac.id), "client_call_id": "call-req-2"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert busy_a.status_code == 409

        # Wrong-role guard: caller cannot accept, callee cannot cancel
        assert (
            api_client.post(
                f"/api/v1/calls/{call_id}/accept/",
                HTTP_AUTHORIZATION=f"Bearer {tok_a}",
            ).status_code
            == 403
        )
        assert (
            api_client.post(
                f"/api/v1/calls/{call_id}/cancel/",
                HTTP_AUTHORIZATION=f"Bearer {tok_b}",
            ).status_code
            == 403
        )


@pytest.mark.django_db
def test_call_lifecycle_duration_cleanup_constraints_and_history_privacy(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a, uid_b, uid_c, conv_id = _seed_call_users()
    tok_a = jwt_keys["mint_token"](sub=str(uid_a), phone="+14155551201")
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), phone="+14155551202")
    tok_c = jwt_keys["mint_token"](sub=str(uid_c), phone="+14155551203")

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        # 1. Accept -> Connected -> End computes connected duration accurately
        r1 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        call_1_id = r1.json()["call"]["id"]
        room_1 = AudioCall.objects.get(id=call_1_id).livekit_room_name

        # Backdate initiated_at & ringing_at to prove ringing time is NOT billed as talk duration
        AudioCall.objects.filter(id=call_1_id).update(
            initiated_at=timezone.now() - timedelta(minutes=2),
            ringing_at=timezone.now() - timedelta(minutes=2),
        )
        acc = api_client.post(
            f"/api/v1/calls/{call_1_id}/accept/",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert acc.status_code == 200
        assert acc.json()["call"]["status"] == "accepted"
        assert acc.json()["livekit"]["token"]

        conn = api_client.post(
            f"/api/v1/calls/{call_1_id}/connection/",
            {"connected": True},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert conn.status_code == 200
        assert conn.json()["call"]["connected_at"] is not None

        # Simulate 25s talk duration cleanly
        AudioCall.objects.filter(id=call_1_id).update(
            connected_at=timezone.now() - timedelta(seconds=25)
        )
        end1 = api_client.post(
            f"/api/v1/calls/{call_1_id}/end/",
            {"reason": "hangup"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert end1.status_code == 200
        assert end1.json()["call"]["status"] == "ended"
        assert 25 <= end1.json()["call"]["duration_seconds"] < 40
        assert room_1 in gw.deleted_rooms

        # Terminal call cannot be accepted again
        assert (
            api_client.post(
                f"/api/v1/calls/{call_1_id}/accept/",
                HTTP_AUTHORIZATION=f"Bearer {tok_b}",
            ).status_code
            == 400
        )

        # 2. Rejected call -> 0s duration, status rejected
        r2 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        c2_id = r2.json()["call"]["id"]
        rej = api_client.post(
            f"/api/v1/calls/{c2_id}/reject/",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert rej.status_code == 200
        assert rej.json()["call"]["status"] == "rejected"
        assert rej.json()["call"]["duration_seconds"] == 0

        # 3. Cancelled call -> status cancelled
        r3 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        c3_id = r3.json()["call"]["id"]
        can = api_client.post(
            f"/api/v1/calls/{c3_id}/cancel/",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert can.status_code == 200
        assert can.json()["call"]["status"] == "cancelled"

        # 4. Ring timeout -> cleanup_stale_calls marks MISSED cleanly
        r4 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        c4_id = r4.json()["call"]["id"]
        AudioCall.objects.filter(id=c4_id).update(
            ring_expires_at=timezone.now() - timedelta(seconds=10)
        )
        call_command("cleanup_stale_calls")
        c4 = AudioCall.objects.get(id=c4_id)
        assert c4.status == AudioCall.Status.MISSED
        assert c4.end_reason == "ring_timeout"

        # History pagination & missed filter & query count bounded
        with CaptureQueriesContext(connection) as ctx:
            hist_page_1 = api_client.get(
                "/api/v1/calls/history/?limit=2",
                HTTP_AUTHORIZATION=f"Bearer {tok_b}",
            )
            assert len(ctx.captured_queries) <= 10
        assert hist_page_1.status_code == 200
        hp1 = hist_page_1.json()
        assert len(hp1["results"]) == 2
        assert hp1["has_more"] is True
        assert hp1["next_cursor"]

        hist_page_2 = api_client.get(
            f"/api/v1/calls/history/?limit=2&before={quote(hp1['next_cursor'], safe='')}",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert hist_page_2.status_code == 200
        assert len(hist_page_2.json()["results"]) == 2

        missed_only = api_client.get(
            "/api/v1/calls/history/?missed=1",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert missed_only.status_code == 200
        assert {item["status"] for item in missed_only.json()["results"]} == {"missed", "rejected"}

        # Outsider cannot read detail
        assert (
            api_client.get(
                f"/api/v1/calls/{call_1_id}/",
                HTTP_AUTHORIZATION=f"Bearer {tok_c}",
            ).status_code
            == 403
        )

    # DB CheckConstraints enforce strict 1:1 audio-only invariant even bypassing serializers
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AudioCall.objects.create(
                direct_conversation_id=uuid.UUID(conv_id),
                call_scope="group",
                media_mode="audio_only",
                caller_auth_user_id=uid_a,
                callee_auth_user_id=uid_b,
                livekit_room_name=f"pmp-c-bad-{uuid.uuid4()}",
                initiated_at=timezone.now(),
                ring_expires_at=timezone.now() + timedelta(seconds=30),
            )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AudioCall.objects.create(
                direct_conversation_id=uuid.UUID(conv_id),
                call_scope="individual",
                media_mode="video",
                caller_auth_user_id=uid_a,
                callee_auth_user_id=uid_b,
                livekit_room_name=f"pmp-c-bad2-{uuid.uuid4()}",
                initiated_at=timezone.now(),
                ring_expires_at=timezone.now() + timedelta(seconds=30),
            )

    # Log scrubber redacts livekit tokens/secrets cleanly
    scrubbed = scrub_sensitive_text(
        "livekit_api_secret=supersecret123 room_token=jwt.abc.def phone=+14155551201"
    )
    assert "supersecret123" not in scrubbed
    assert "jwt.abc.def" not in scrubbed
    assert "+14155551201" not in scrubbed


async def _connect_ws_user(api_client: object, token: str) -> WebsocketCommunicator:
    resp = await database_sync_to_async(api_client.post)(
        "/api/v1/ws/ticket/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_ORIGIN="http://localhost:5173",
    )
    assert resp.status_code == 201
    comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected, _ = await comm.connect()
    assert connected is True
    await comm.send_json_to({"type": "auth.authenticate", "ticket": resp.json()["ticket"]})
    ready = await comm.receive_json_from(timeout=2)
    assert ready["type"] == "auth.ready"
    return comm


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_ws_call_signaling_blocking_cutoff_and_webhook_reconciliation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid_a, uid_b, _uid_c, conv_id = await database_sync_to_async(_seed_call_users)()
    tok_a = jwt_keys["mint_token"](
        sub=str(uid_a), phone="+14155559901", session_id=str(uuid.uuid4())
    )
    tok_b = jwt_keys["mint_token"](
        sub=str(uid_b), phone="+14155559902", session_id=str(uuid.uuid4())
    )

    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw)
    with override_livekit_gateway(gw):
        comm_a = await _connect_ws_user(api_client, tok_a)
        comm_b = await _connect_ws_user(api_client, tok_b)

        try:
            # 1. Caller initiates via WS -> caller gets call.ringing + token, callee call.incoming
            await comm_a.send_json_to(
                {
                    "type": "call.initiate",
                    "conversation_id": conv_id,
                    "client_call_id": "ws-call-1",
                }
            )
            ring_a = await comm_a.receive_json_from(timeout=2)
            assert ring_a["type"] == "call.ringing"
            assert ring_a["livekit"]["token"]
            call_id = ring_a["call"]["id"]

            incoming_b = await comm_b.receive_json_from(timeout=2)
            assert incoming_b["type"] == "call.incoming"
            assert incoming_b["call"]["id"] == call_id
            assert incoming_b["call"]["peer_display_name"] == "Aarav Sharma"
            assert "livekit" not in incoming_b
            assert E164_REGEX.search(json.dumps(incoming_b)) is None

            # 2. Callee accepts via WS -> receives call.accepted + token; peer notified
            await comm_b.send_json_to({"type": "call.accept", "call_id": call_id})
            accepted_a = await comm_a.receive_json_from(timeout=2)
            assert accepted_a["type"] == "call.accepted"

            accepted_b_1 = await comm_b.receive_json_from(timeout=2)
            accepted_b_2 = await comm_b.receive_json_from(timeout=2)
            assert accepted_b_1["type"] == "call.accepted"
            assert accepted_b_2["type"] == "call.accepted"
            assert any(
                "livekit" in ev and ev["livekit"]["token"] for ev in (accepted_b_1, accepted_b_2)
            )

            # 3. Signed LiveKit participant_joined webhook updates DB participant state
            caller_part = await database_sync_to_async(
                AudioCallParticipant.objects.get
            )(call_id=call_id, auth_user_id=uid_a)
            call_row = await database_sync_to_async(AudioCall.objects.get)(id=call_id)
            hook_body = json.dumps(
                {
                    "event": "participant_joined",
                    "id": f"ev-{uuid.uuid4()}",
                    "room": {"name": call_row.livekit_room_name},
                    "participant": {"identity": str(caller_part.livekit_identity)},
                }
            )
            # Unsigned webhook rejected fail-closed
            bad_hook = await database_sync_to_async(api_client.post)(
                "/api/v1/webhooks/livekit/",
                data=hook_body,
                content_type="application/json",
            )
            assert bad_hook.status_code == 403

            good_hook = await database_sync_to_async(api_client.post)(
                "/api/v1/webhooks/livekit/",
                data=hook_body,
                content_type="application/json",
                HTTP_AUTHORIZATION=_sign_webhook_header(gw, hook_body),
            )
            assert good_hook.status_code == 200
            assert good_hook.json()["processed"] is True
            await database_sync_to_async(caller_part.refresh_from_db)()
            assert caller_part.state == AudioCallParticipant.State.JOINED

            # 4. Blocking mid-call immediately terminates call & kicks/deletes LiveKit room
            from apps.contacts.services import block_user

            def _do_block() -> dict:
                with rls_user_atomic(uid_a):
                    return block_user(
                        blocker_auth_user_id=uid_a,
                        target_type="direct_conversation",
                        target_id=uuid.UUID(conv_id),
                    )

            block_res = await database_sync_to_async(_do_block)()
            assert block_res["display_name"] == "Meera Patel"
            ended_b = await comm_b.receive_json_from(timeout=2)
            assert ended_b["type"] == "call.ended"
            assert ended_b["reason"] == "unavailable"
            assert ended_b["call"]["end_reason"] == "unavailable"
            ended_a = await comm_a.receive_json_from(timeout=2)
            assert ended_a["type"] == "call.ended"
            assert ended_a["reason"] == "blocked"
            await database_sync_to_async(call_row.refresh_from_db)()
            assert call_row.status == AudioCall.Status.ENDED
            assert call_row.end_reason == "blocked"
            assert call_row.livekit_room_name in gw.deleted_rooms
            assert await database_sync_to_async(
                UserBlock.objects.filter(
                    blocker_auth_user_id=uid_a, blocked_auth_user_id=uid_b
                ).exists
            )()

            # Token refresh denied after block/end
            denied_tok = await database_sync_to_async(api_client.post)(
                f"/api/v1/calls/{call_id}/token/",
                HTTP_AUTHORIZATION=f"Bearer {tok_b}",
            )
            assert denied_tok.status_code in (400, 403)

            # 5. Start a fresh pair & verify room_finished webhook ends abandoned call
            uid_x, uid_y, _z, conv_xy = await database_sync_to_async(_seed_call_users)()
            tok_x = jwt_keys["mint_token"](sub=str(uid_x), phone="+14155559905")
            r_xy = await database_sync_to_async(api_client.post)(
                "/api/v1/calls/",
                {"conversation_id": conv_xy},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_x}",
            )
            assert r_xy.status_code == 201
            xy_id = r_xy.json()["call"]["id"]
            xy_row = await database_sync_to_async(AudioCall.objects.get)(id=xy_id)
            fin_body = json.dumps(
                {
                    "event": "room_finished",
                    "id": f"ev-{uuid.uuid4()}",
                    "room": {"name": xy_row.livekit_room_name},
                }
            )
            fin_hook = await database_sync_to_async(api_client.post)(
                "/api/v1/webhooks/livekit/",
                data=fin_body,
                content_type="application/json",
                HTTP_AUTHORIZATION=_sign_webhook_header(gw, fin_body),
            )
            assert fin_hook.status_code == 200
            await database_sync_to_async(xy_row.refresh_from_db)()
            assert xy_row.status == AudioCall.Status.MISSED
            assert await database_sync_to_async(
                AudioCallEvent.objects.filter(call=xy_row, event_type="missed").exists
            )()
        finally:
            await comm_a.disconnect()
            await comm_b.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_concurrent_initiations_room_rollback_and_db_active_exclusivity(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid_a, uid_b, uid_c, conv_ab = await database_sync_to_async(_seed_call_users)()

    def _seed_ac() -> str:
        with rls_user_atomic(uid_c):
            authorize_direct_conversation(user_a=uid_c, user_b=uid_b, granted_by=uid_c)
            conv_cb, _ = create_or_get_direct_conversation(
                actor_auth_user_id=uid_c, recipient_auth_user_id=uid_b
            )
            return str(conv_cb.id)

    conv_cb = await database_sync_to_async(_seed_ac)()
    tok_a = jwt_keys["mint_token"](
        sub=str(uid_a), phone="+14155557001", session_id=str(uuid.uuid4())
    )
    tok_c = jwt_keys["mint_token"](
        sub=str(uid_c), phone="+14155557003", session_id=str(uuid.uuid4())
    )

    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw)

    comm_a = await _connect_ws_user(api_client, tok_a)
    comm_c = await _connect_ws_user(api_client, tok_c)
    try:
        # Two callers race to initiate calls to the exact same callee B over WS
        await asyncio.gather(
            comm_a.send_json_to(
                {"type": "call.initiate", "conversation_id": conv_ab, "client_call_id": "race-1"}
            ),
            comm_c.send_json_to(
                {"type": "call.initiate", "conversation_id": conv_cb, "client_call_id": "race-2"}
            ),
        )
        res_a = await comm_a.receive_json_from(timeout=3)
        res_c = await comm_c.receive_json_from(timeout=3)
        types = sorted([res_a["type"], res_c["type"]])
        assert types == ["call.ringing", "error"]
        err_msg = res_a if res_a["type"] == "error" else res_c
        assert err_msg["code"] == "call_conflict"
        assert await database_sync_to_async(AudioCall.objects.count)() == 1
        assert len(gw.rooms) == 1

        # DB constraint uq_call_participant_one_active forbids a second active participant row
        active_call = await database_sync_to_async(AudioCall.objects.first)()
        assert active_call is not None

        def _try_dup_active_part() -> None:
            with transaction.atomic():
                AudioCallParticipant.objects.create(
                    call=active_call,
                    auth_user_id=uid_b,
                    role=AudioCallParticipant.Role.CALLEE,
                    is_active=True,
                )

        with pytest.raises(IntegrityError):
            await database_sync_to_async(_try_dup_active_part)()
    finally:
        await comm_a.disconnect()
        await comm_c.disconnect()

    # Room cleanup on failure: if token minting fails after create_audio_room, room is deleted
    uid_1, uid_2, _3, conv_12 = await database_sync_to_async(_seed_call_users)()
    tok_1 = jwt_keys["mint_token"](sub=str(uid_1), phone="+14155557011")

    def _boom_mint(**_kwargs: object) -> tuple[str, int]:
        raise RuntimeError("transient signing error")

    gw_fail = InMemoryLiveKitGateway()
    monkeypatch.setattr(gw_fail, "mint_participant_audio_token", _boom_mint)
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw_fail)
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw_fail)
    before_calls = await database_sync_to_async(AudioCall.objects.count)()
    fail_resp = await database_sync_to_async(api_client.post)(
        "/api/v1/calls/",
        {"conversation_id": conv_12, "client_call_id": "fail-room"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_1}",
    )
    assert fail_resp.status_code == 500
    assert await database_sync_to_async(AudioCall.objects.count)() == before_calls
    assert len(gw_fail.rooms) == 0
    assert len(gw_fail.deleted_rooms) == 1


@pytest.mark.django_db
def test_block_races_connection_guards_and_privacy_masking(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    from apps.contacts.services import block_user

    uid_a, uid_b, _uid_c, conv_id = _seed_call_users()
    tok_a = jwt_keys["mint_token"](sub=str(uid_a), phone="+14155558001")
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), phone="+14155558002")

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        # 1. Block vs Accept race + ringing connection-state rejection
        r1 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert r1.status_code == 201
        c1_id = r1.json()["call"]["id"]

        # Unaccepted ringing call MUST reject /connection/ updates
        assert (
            api_client.post(
                f"/api/v1/calls/{c1_id}/connection/",
                {"connected": True},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_a}",
            ).status_code
            == 400
        )

        # User B creates block just before / instead of accepting
        with rls_user_atomic(uid_b):
            block_user(
                blocker_auth_user_id=uid_b,
                target_type="direct_conversation",
                target_id=uuid.UUID(conv_id),
            )

        # Now accepting is rejected (call already terminated by block -> 400/403)
        acc_after_blk = api_client.post(
            f"/api/v1/calls/{c1_id}/accept/",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert acc_after_blk.status_code in (400, 403)

        # Blocked peer A cannot restore call via /active/ or /token/, nor see 'blocked'
        active_a = api_client.get("/api/v1/calls/active/", HTTP_AUTHORIZATION=f"Bearer {tok_a}")
        assert active_a.status_code == 200
        assert active_a.json()["active_call"] is None
        hist_a = api_client.get("/api/v1/calls/history/", HTTP_AUTHORIZATION=f"Bearer {tok_a}")
        assert hist_a.json()["results"][0]["end_reason"] == "unavailable"
        assert "blocked" not in json.dumps(hist_a.json())

        hist_b = api_client.get("/api/v1/calls/history/", HTTP_AUTHORIZATION=f"Bearer {tok_b}")
        assert hist_b.json()["results"][0]["end_reason"] == "blocked"

        # Verify UserBlock persisted & reconnection/token mint fail closed even if block happens
        # concurrently with an existing accepted call
        UserBlock.objects.all().delete()
        from apps.messaging.models import DirectConversationAuthorization

        DirectConversationAuthorization.objects.filter(
            user_low_auth_id=min(uid_a, uid_b),
            user_high_auth_id=max(uid_a, uid_b),
        ).update(revoked_at=None)

        r2 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert r2.status_code == 201
        c2_id = r2.json()["call"]["id"]
        assert (
            api_client.post(
                f"/api/v1/calls/{c2_id}/accept/", HTTP_AUTHORIZATION=f"Bearer {tok_b}"
            ).status_code
            == 200
        )

        # Simulate raw block insert (race before termination hook ran), then check reconnect/token
        with rls_user_atomic(uid_a):
            UserBlock.objects.create(blocker_auth_user_id=uid_a, blocked_auth_user_id=uid_b)
        conn_blocked = api_client.post(
            f"/api/v1/calls/{c2_id}/connection/",
            {"connected": True},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        )
        assert conn_blocked.status_code == 403
        assert (
            api_client.post(
                f"/api/v1/calls/{c2_id}/token/", HTTP_AUTHORIZATION=f"Bearer {tok_b}"
            ).status_code
            in (400, 403)
        )


@pytest.mark.django_db
def test_webhook_duplicate_out_of_order_and_stale_cleanup_policies(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    from apps.calls.services import expire_overdue_calls

    uid_a, uid_b, _uid_c, conv_id = _seed_call_users()
    tok_a = jwt_keys["mint_token"](sub=str(uid_a), phone="+14155558101")
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), phone="+14155558102")

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        # 1. Start, accept, connect, disconnect -> recover -> disconnect -> end (duration accuracy!)
        r1 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        c1_id = r1.json()["call"]["id"]
        assert (
            api_client.post(
                f"/api/v1/calls/{c1_id}/accept/", HTTP_AUTHORIZATION=f"Bearer {tok_b}"
            ).status_code
            == 200
        )
        c1 = AudioCall.objects.get(id=c1_id)
        part_a = AudioCallParticipant.objects.get(call=c1, auth_user_id=uid_a)
        orig_identity = part_a.livekit_identity

        # Duplicate webhook event ID is deduplicated idempotently
        now_ts = int(time.time())
        dup_ev_id = f"ev-dup-{uuid.uuid4()}"
        join_body = json.dumps(
            {
                "event": "participant_joined",
                "id": dup_ev_id,
                "createdAt": now_ts,
                "room": {"name": c1.livekit_room_name},
                "participant": {"identity": str(orig_identity)},
            }
        )
        h1 = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=join_body,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, join_body),
        )
        assert h1.status_code == 200
        assert h1.json()["duplicate"] is False
        ev_cnt_before = AudioCallEvent.objects.filter(call=c1).count()

        h2 = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=join_body,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, join_body),
        )
        assert h2.status_code == 200
        assert h2.json()["duplicate"] is True
        assert AudioCallEvent.objects.filter(call=c1).count() == ev_cnt_before

        # Out-of-order stale join (timestamp earlier than left_at) cannot resurrect LEFT state
        part_b = AudioCallParticipant.objects.get(call=c1, auth_user_id=uid_b)
        left_body = json.dumps(
            {
                "event": "participant_left",
                "id": f"ev-left-{uuid.uuid4()}",
                "createdAt": now_ts + 20,
                "room": {"name": c1.livekit_room_name},
                "participant": {"identity": str(part_b.livekit_identity)},
            }
        )
        assert (
            api_client.post(
                "/api/v1/webhooks/livekit/",
                data=left_body,
                content_type="application/json",
                HTTP_AUTHORIZATION=_sign_webhook_header(gw, left_body),
            ).status_code
            == 200
        )
        stale_join_body = json.dumps(
            {
                "event": "participant_joined",
                "id": f"ev-oldjoin-{uuid.uuid4()}",
                "createdAt": now_ts + 5,
                "room": {"name": c1.livekit_room_name},
                "participant": {"identity": str(part_b.livekit_identity)},
            }
        )
        assert (
            api_client.post(
                "/api/v1/webhooks/livekit/",
                data=stale_join_body,
                content_type="application/json",
                HTTP_AUTHORIZATION=_sign_webhook_header(gw, stale_join_body),
            ).status_code
            == 200
        )
        part_b.refresh_from_db()
        assert part_b.state == AudioCallParticipant.State.LEFT

        # Token refresh on reconnect preserves the SAME ephemeral livekit_identity
        assert (
            api_client.post(
                f"/api/v1/calls/{c1_id}/connection/",
                {"connected": True},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_a}",
            ).status_code
            == 200
        )
        refreshed = api_client.post(
            f"/api/v1/calls/{c1_id}/token/", HTTP_AUTHORIZATION=f"Bearer {tok_a}"
        )
        assert refreshed.status_code == 200
        decoded_ref = jwt.decode(
            refreshed.json()["livekit"]["token"],
            gw.api_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        assert decoded_ref["sub"] == str(orig_identity)

        # Simulate 40s connected_at with 18s disconnected interval -> net duration excludes 18s!
        assert (
            api_client.post(
                f"/api/v1/calls/{c1_id}/connection/",
                {"connected": False},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_a}",
            ).status_code
            == 200
        )
        AudioCall.objects.filter(id=c1_id).update(
            connected_at=timezone.now() - timedelta(seconds=40),
            disconnected_at=timezone.now() - timedelta(seconds=18),
        )
        end_res = api_client.post(
            f"/api/v1/calls/{c1_id}/end/",
            {"reason": "hangup"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert end_res.status_code == 200
        # 40s elapsed - 18s disconnected = ~22s (strictly < 30s!)
        assert 20 <= end_res.json()["call"]["duration_seconds"] <= 26

        # Delayed room_finished webhook after call already ended never alters duration/status
        fin_after = json.dumps(
            {
                "event": "room_finished",
                "id": f"ev-fin-late-{uuid.uuid4()}",
                "createdAt": now_ts + 100,
                "room": {"name": c1.livekit_room_name},
            }
        )
        assert (
            api_client.post(
                "/api/v1/webhooks/livekit/",
                data=fin_after,
                content_type="application/json",
                HTTP_AUTHORIZATION=_sign_webhook_header(gw, fin_after),
            ).status_code
            == 200
        )
        c1.refresh_from_db()
        assert c1.end_reason == "hangup"

        # 2. Hung ACCEPTED call never connected past connect_timeout -> cleaned cleanly to FAILED
        r2 = api_client.post(
            "/api/v1/calls/",
            {"conversation_id": conv_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        c2_id = r2.json()["call"]["id"]
        assert (
            api_client.post(
                f"/api/v1/calls/{c2_id}/accept/", HTTP_AUTHORIZATION=f"Bearer {tok_b}"
            ).status_code
            == 200
        )
        AudioCall.objects.filter(id=c2_id).update(
            accepted_at=timezone.now() - timedelta(seconds=120)
        )
        call_command("cleanup_stale_calls")
        c2 = AudioCall.objects.get(id=c2_id)
        assert c2.status == AudioCall.Status.FAILED
        assert c2.end_reason == "connect_timeout"
        assert c2.duration_seconds == 0
        assert not AudioCallParticipant.objects.filter(call=c2, is_active=True).exists()

        # Idempotent second run changes 0 rows
        second_sweep = expire_overdue_calls(include_stale_active=True)
        assert second_sweep["missed_count"] == 0
        assert second_sweep["connect_timeout_count"] == 0

    # Log scrubber redacts room names & LiveKit identities cleanly
    scrubbed_call = scrub_sensitive_text(
        "Failed call livekit_room_name=pmp-c-SecretRoomName99 "
        "livekit_identity=12345678-1234-5678-1234-567812345678 pmp-c-AnotherRoomABC"
    )
    assert "SecretRoomName99" not in scrubbed_call
    assert "AnotherRoomABC" not in scrubbed_call
    assert "12345678-1234-5678-1234-567812345678" not in scrubbed_call
