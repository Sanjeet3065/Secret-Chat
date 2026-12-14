"""ASGI WebSocket authentication, single-use ticket replay, origin, and disconnect tests."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator

from apps.common import ws_auth
from apps.common.redis_client import hash_identifier
from apps.common.ws_auth import WS_MAX_CONNECTIONS_PER_USER, build_redis_key
from apps.profiles.models import UserProfile
from apps.sessions.models import UserSession
from config.asgi import application


@pytest.mark.asyncio
async def test_websocket_rejects_url_query_tokens_missing_and_bad_origin() -> None:
    for param in ("token", "access_token", "ticket", "jwt"):
        bad_qs_comm = WebsocketCommunicator(
            application,
            f"/ws/v1/connect/?{param}=should-never-be-in-url",
            headers=[(b"origin", b"http://localhost:5173")],
        )
        connected, close_code = await bad_qs_comm.connect()
        assert connected is False
        assert close_code == 4400

    missing_origin_comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[],
    )
    connected_m, close_code_m = await missing_origin_comm.connect()
    assert connected_m is False
    assert close_code_m == 4403

    bad_origin_comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"https://evil-attacker.example.com")],
    )
    connected2, close_code2 = await bad_origin_comm.connect()
    assert connected2 is False
    assert close_code2 == 4403


@pytest.mark.asyncio
async def test_websocket_unauthenticated_timeout_closes_with_4401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ws_auth, "WS_AUTH_TIMEOUT_SECONDS", 0.05)
    comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected, _ = await comm.connect()
    assert connected is True

    msg = await comm.receive_output(timeout=2)
    assert msg["type"] == "websocket.close"
    assert msg["code"] == 4401


@pytest.mark.asyncio
async def test_websocket_rejects_unauthenticated_and_invalid_tickets(fake_redis: object) -> None:
    comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected, _ = await comm.connect()
    assert connected is True

    # Sending non-auth chat message before authenticating fails closed
    await comm.send_json_to({"type": "msg.send", "text": "hello"})
    msg = await comm.receive_output(timeout=2)
    assert msg["type"] == "websocket.close"
    assert msg["code"] == 4401

    comm2 = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected2, _ = await comm2.connect()
    assert connected2 is True
    await comm2.send_json_to({"type": "auth.authenticate", "ticket": "forged-or-expired-ticket"})
    msg2 = await comm2.receive_output(timeout=2)
    assert msg2["type"] == "websocket.close"
    assert msg2["code"] == 4401


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_websocket_valid_ticket_flow_replay_prevention_and_phase04_boundary(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    token = jwt_keys["mint_token"](sub=user_id, session_id=session_id)

    ticket_resp = api_client.post(
        "/api/v1/ws/ticket/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_ORIGIN="http://localhost:5173",
    )
    assert ticket_resp.status_code == 201
    ticket_body = ticket_resp.json()
    raw_ticket = ticket_body["ticket"]
    assert ticket_body["purpose"] == "ws_connect"
    # Redis must store ONLY SHA-256 hash of ticket, never plaintext ticket
    assert fake_redis.exists(build_redis_key("ws", "ticket", raw_ticket)) == 0
    assert fake_redis.exists(build_redis_key("ws", "ticket", hash_identifier(raw_ticket))) == 1

    comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected, _ = await comm.connect()
    assert connected is True

    await comm.send_json_to({"type": "auth.authenticate", "ticket": raw_ticket})
    ready = await comm.receive_json_from(timeout=2)
    assert ready["type"] == "auth.ready"
    assert ready["status"] == "connected"

    # Ticket was atomically consumed on first use
    assert fake_redis.exists(build_redis_key("ws", "ticket", hash_identifier(raw_ticket))) == 0

    # Health ping/pong succeeds
    await comm.send_json_to({"type": "ping"})
    pong = await comm.receive_json_from(timeout=2)
    assert pong["type"] == "pong"

    # Future Phase 05 messaging events remain disabled
    await comm.send_json_to({"type": "msg.send", "body": "disallowed"})
    err = await comm.receive_json_from(timeout=2)
    assert err["type"] == "error"
    assert err["code"] == "unsupported_phase_operation"

    await comm.disconnect()
    # Active connection slot cleaned up on disconnect
    assert fake_redis.exists(build_redis_key("ws", "conn", user_id)) == 0

    # Replaying the consumed ticket must fail with 4401
    replay_comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected_r, _ = await replay_comm.connect()
    assert connected_r is True
    await replay_comm.send_json_to({"type": "auth.authenticate", "ticket": raw_ticket})
    msg_r = await replay_comm.receive_output(timeout=2)
    assert msg_r["type"] == "websocket.close"
    assert msg_r["code"] == 4401


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_websocket_connection_limit_4429_and_disconnect_decrement(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    user_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    token = jwt_keys["mint_token"](sub=user_id, session_id=session_id)
    conn_key = build_redis_key("ws", "conn", user_id)

    active_comms: list[WebsocketCommunicator] = []
    try:
        for _ in range(WS_MAX_CONNECTIONS_PER_USER):
            ticket_resp = api_client.post(
                "/api/v1/ws/ticket/",
                HTTP_AUTHORIZATION=f"Bearer {token}",
                HTTP_ORIGIN="http://localhost:5173",
            )
            assert ticket_resp.status_code == 201
            comm = WebsocketCommunicator(
                application,
                "/ws/v1/connect/",
                headers=[(b"origin", b"http://localhost:5173")],
            )
            connected, _ = await comm.connect()
            assert connected is True
            await comm.send_json_to(
                {"type": "auth.authenticate", "ticket": ticket_resp.json()["ticket"]}
            )
            ready = await comm.receive_json_from(timeout=2)
            assert ready["type"] == "auth.ready"
            active_comms.append(comm)

        assert int(fake_redis.get(conn_key) or "0") == WS_MAX_CONNECTIONS_PER_USER

        # 6th concurrent connection must be rejected with close code 4429
        extra_ticket = api_client.post(
            "/api/v1/ws/ticket/",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_ORIGIN="http://localhost:5173",
        )
        assert extra_ticket.status_code == 201
        overflow_comm = WebsocketCommunicator(
            application,
            "/ws/v1/connect/",
            headers=[(b"origin", b"http://localhost:5173")],
        )
        connected_x, _ = await overflow_comm.connect()
        assert connected_x is True
        await overflow_comm.send_json_to(
            {"type": "auth.authenticate", "ticket": extra_ticket.json()["ticket"]}
        )
        msg_x = await overflow_comm.receive_output(timeout=2)
        assert msg_x["type"] == "websocket.close"
        assert msg_x["code"] == 4429
        assert int(fake_redis.get(conn_key) or "0") == WS_MAX_CONNECTIONS_PER_USER

        # Disconnecting one slot decrements counter and permits a fresh connection
        first = active_comms.pop()
        await first.disconnect()
        assert int(fake_redis.get(conn_key) or "0") == WS_MAX_CONNECTIONS_PER_USER - 1
    finally:
        for comm in active_comms:
            await comm.disconnect()

    assert fake_redis.exists(conn_key) == 0


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_websocket_provisioning_runs_inside_rls_user_atomic_context(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_uuid = uuid.uuid4()
    session_id = str(uuid.uuid4())
    token = jwt_keys["mint_token"](sub=str(user_uuid), session_id=session_id)

    recorded_contexts: list[tuple[uuid.UUID, bool]] = []
    real_rls_user_atomic = ws_auth.rls_user_atomic

    @contextmanager
    def spy_rls_user_atomic(auth_user_id: uuid.UUID, *, allow_identity_mapping: bool = False):
        recorded_contexts.append((auth_user_id, allow_identity_mapping))
        with real_rls_user_atomic(
            auth_user_id,
            allow_identity_mapping=allow_identity_mapping,
        ):
            yield

    monkeypatch.setattr(ws_auth, "rls_user_atomic", spy_rls_user_atomic)

    ticket_resp = api_client.post(
        "/api/v1/ws/ticket/",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_ORIGIN="http://localhost:5173",
    )
    assert ticket_resp.status_code == 201

    comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    connected, _ = await comm.connect()
    assert connected is True
    await comm.send_json_to({"type": "auth.authenticate", "ticket": ticket_resp.json()["ticket"]})
    ready = await comm.receive_json_from(timeout=2)
    assert ready["type"] == "auth.ready"
    await comm.disconnect()

    assert recorded_contexts == [(user_uuid, False)]

    @database_sync_to_async
    def _verify_persisted() -> tuple[bool, bool]:
        return (
            UserProfile.objects.filter(auth_user_id=user_uuid).exists(),
            UserSession.objects.filter(
                auth_user_id=user_uuid,
                session_reference=hash_identifier(session_id),
            ).exists(),
        )

    profile_exists, session_exists = await _verify_persisted()
    assert profile_exists is True
    assert session_exists is True

    # Also verify PostgreSQL GUC set_config / clear execution when vendor == 'postgresql'
    guc_calls: list[tuple[str, list | None]] = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: guc_calls.append((sql, params))

    class _FakeAtomic:
        def __enter__(self) -> None:
            return None

        def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> bool:
            return False

    class _FakePgConnection:
        vendor = "postgresql"
        needs_rollback = False
        closed_in_transaction = False
        connection = object()
        in_atomic_block = True

        @contextmanager
        def cursor(self):
            yield mock_cursor

    with monkeypatch.context() as mp:
        mp.setattr("apps.common.db_context.connection", _FakePgConnection())
        mp.setattr("apps.common.db_context.transaction.atomic", lambda: _FakeAtomic())
        mp.setattr(
            "apps.common.ws_auth.ensure_user_records",
            lambda **_kw: (MagicMock(account_status="active"), MagicMock()),
        )
        ok = await ws_auth._check_account_active_and_provision(str(user_uuid), "")

    assert ok is True
    assert len(guc_calls) == 2
    assert guc_calls[0][1] == [str(user_uuid), "off"]
    assert "set_config('app.current_auth_user_id', '', true)" in guc_calls[1][0]
