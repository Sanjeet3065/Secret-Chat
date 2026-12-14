"""Multi-user WebSocket messaging, receipts, typing TTL, reconnect sync & latency tests."""

from __future__ import annotations

import json
import re
import time
import uuid

import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.services import ensure_user_records
from apps.common.db_context import rls_user_atomic
from apps.common.redis_client import build_redis_key, hash_identifier
from apps.messaging.realtime import (
    TYPING_KEY_TTL_SECONDS,
    is_typing_active_in_redis,
    set_typing_state_in_redis,
)
from apps.messaging.services import authorize_direct_conversation, create_or_get_direct_conversation
from apps.privacy.models import PrivacySettings
from config.asgi import application

E164_REGEX = re.compile(r"\+[1-9]\d{6,14}")


@database_sync_to_async
def _seed_user_pair() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    uid_c = uuid.uuid4()
    for uid, name in ((uid_a, "Aarav"), (uid_b, "Meera"), (uid_c, "Outsider")):
        with rls_user_atomic(uid):
            prof, _ = ensure_user_records(auth_user_id=uid)
            prof.display_name = name
            prof.save(update_fields=["display_name"])

    with rls_user_atomic(uid_a):
        authorize_direct_conversation(user_a=uid_a, user_b=uid_b, granted_by=uid_a)
        conv, _ = create_or_get_direct_conversation(
            actor_auth_user_id=uid_a,
            recipient_auth_user_id=uid_b,
        )
    return uid_a, uid_b, uid_c, str(conv.id)


@database_sync_to_async
def _set_read_receipts(uid: uuid.UUID, enabled: bool) -> None:
    with rls_user_atomic(uid):
        PrivacySettings.objects.filter(auth_user_id=uid).update(read_receipts_enabled=enabled)


async def _connect_ws(api_client: object, token: str) -> WebsocketCommunicator:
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
async def test_realtime_multiuser_multidevice_receipts_typing_and_sync(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a, uid_b, uid_c, conv_id = await _seed_user_pair()
    tok_a = jwt_keys["mint_token"](
        sub=str(uid_a),
        phone="+14155553001",
        session_id=str(uuid.uuid4()),
    )
    tok_a2 = jwt_keys["mint_token"](
        sub=str(uid_a),
        phone="+14155553001",
        session_id=str(uuid.uuid4()),
    )
    tok_b = jwt_keys["mint_token"](
        sub=str(uid_b),
        phone="+14155553002",
        session_id=str(uuid.uuid4()),
    )
    tok_c = jwt_keys["mint_token"](
        sub=str(uid_c),
        phone="+14155553003",
        session_id=str(uuid.uuid4()),
    )

    ws_a1 = await _connect_ws(api_client, tok_a)
    ws_a2 = await _connect_ws(api_client, tok_a2)
    ws_b = await _connect_ws(api_client, tok_b)
    ws_c = await _connect_ws(api_client, tok_c)

    try:
        # 1. Outsider C cannot subscribe to A-B conversation group
        await ws_c.send_json_to({"type": "conversation.sync", "conversation_id": conv_id})
        err_c = await ws_c.receive_json_from(timeout=2)
        assert err_c["type"] == "error"
        assert err_c["code"] == "forbidden_conversation"

        # 2. Oversized WS payload rejected cleanly
        await ws_a1.send_json_to(
            {"type": "message.send", "conversation_id": conv_id, "content": "a" * 17000}
        )
        size_err = await ws_a1.receive_json_from(timeout=2)
        assert size_err["type"] == "error"
        assert size_err["code"] == "payload_too_large"

        # 3. Typing indicator stored in Redis (with TTL) and broadcast; cleared on send
        await ws_a1.send_json_to({"type": "message.typing", "conversation_id": conv_id})
        typing_ev = await ws_b.receive_json_from(timeout=2)
        assert typing_ev["type"] == "typing.started"
        assert typing_ev["display_name"] == "Aarav"
        assert str(uid_a) not in json.dumps(typing_ev)
        assert await database_sync_to_async(
            lambda: is_typing_active_in_redis(conversation_id=conv_id, user_auth_user_id=str(uid_a))
        )()
        _a2_typing = await ws_a2.receive_json_from(timeout=2)
        assert _a2_typing["type"] == "typing.started"

        # Verify Redis typing TTL key exists (>0s, <=5s)
        typing_redis_key = build_redis_key("typing", conv_id, hash_identifier(str(uid_a)))
        assert 0 < fake_redis.ttl(typing_redis_key) <= 5

        # Explicit typing stop clears Redis and emits typing.stopped
        await ws_a1.send_json_to({"type": "message.typing.stop", "conversation_id": conv_id})
        stopped_b = await ws_b.receive_json_from(timeout=2)
        assert stopped_b["type"] == "typing.stopped"
        _stopped_a2 = await ws_a2.receive_json_from(timeout=2)
        assert _stopped_a2["type"] == "typing.stopped"
        assert not await database_sync_to_async(
            lambda: is_typing_active_in_redis(conversation_id=conv_id, user_auth_user_id=str(uid_a))
        )()

        # 4. Commit-before-ACK message.send + multi-device sync + outsider isolation + zero phones
        client_id = str(uuid.uuid4())
        await ws_a1.send_json_to(
            {
                "type": "message.send",
                "conversation_id": conv_id,
                "client_message_id": client_id,
                "content": "Real-time hello",
            }
        )
        ack_a1 = await ws_a1.receive_json_from(timeout=2)
        assert ack_a1["type"] == "message.sent"
        assert ack_a1["persisted"] is True
        assert ack_a1["duplicate"] is False
        assert ack_a1["message"]["seq_num"] == 1
        assert ack_a1["message"]["is_from_self"] is True

        created_b = await ws_b.receive_json_from(timeout=2)
        assert created_b["type"] == "message.created"
        assert created_b["message"]["seq_num"] == 1
        assert created_b["message"]["is_from_self"] is False
        assert not E164_REGEX.search(json.dumps(created_b))
        assert str(uid_a) not in json.dumps(created_b)

        synced_a2 = await ws_a2.receive_json_from(timeout=2)
        assert synced_a2["type"] == "message.created"
        assert synced_a2["message"]["is_from_self"] is True

        assert await ws_c.receive_nothing(timeout=0.1) is True

        # Retry exact same client_message_id over WS returns duplicate=True without double broadcast
        await ws_a1.send_json_to(
            {
                "type": "message.send",
                "conversation_id": conv_id,
                "client_message_id": client_id,
                "content": "Real-time hello",
            }
        )
        dup_ack = await ws_a1.receive_json_from(timeout=2)
        assert dup_ack["type"] == "message.sent"
        assert dup_ack["duplicate"] is True
        assert dup_ack["message"]["seq_num"] == 1
        assert await ws_b.receive_nothing(timeout=0.1) is True

        # 5. Delivery acknowledgement reaches sender's devices
        await ws_b.send_json_to(
            {"type": "message.delivered", "conversation_id": conv_id, "up_to_seq": 1}
        )
        deliv_a1 = await ws_a1.receive_json_from(timeout=2)
        assert deliv_a1["type"] == "message.delivered"
        assert deliv_a1["up_to_seq"] == 1
        _deliv_a2 = await ws_a2.receive_json_from(timeout=2)
        _deliv_b = await ws_b.receive_json_from(timeout=2)

        # 6A. Read with read_receipts_enabled=False: clears B unread without leaking seen to A
        await ws_b.send_json_to(
            {"type": "message.read", "conversation_id": conv_id, "up_to_seq": 1}
        )
        unread_b = await ws_b.receive_json_from(timeout=2)
        assert unread_b["type"] == "conversation.updated"
        assert unread_b["unread_count"] == 0
        assert await ws_a1.receive_nothing(timeout=0.1) is True

        # 6B. With read_receipts_enabled=True -> B sends seq 2, A reads and B receives read
        await _set_read_receipts(uid_a, True)
        await _set_read_receipts(uid_b, True)
        await ws_b.send_json_to(
            {"type": "message.send", "conversation_id": conv_id, "content": "Reply from Meera"}
        )
        b_ack = await ws_b.receive_json_from(timeout=2)
        assert b_ack["message"]["seq_num"] == 2
        a1_rx = await ws_a1.receive_json_from(timeout=2)
        a2_rx = await ws_a2.receive_json_from(timeout=2)
        assert a1_rx["message"]["seq_num"] == 2
        assert a2_rx["message"]["seq_num"] == 2

        await ws_a1.send_json_to(
            {"type": "message.read", "conversation_id": conv_id, "up_to_seq": 2}
        )
        _a1_conv_upd = await ws_a1.receive_json_from(timeout=2)
        _a2_conv_upd = await ws_a2.receive_json_from(timeout=2)
        read_b = await ws_b.receive_json_from(timeout=2)
        assert read_b["type"] == "message.read"
        assert read_b["up_to_seq"] == 2
        assert (await ws_a1.receive_json_from(timeout=2))["type"] == "message.read"
        assert (await ws_a2.receive_json_from(timeout=2))["type"] == "message.read"

        # 7. Disconnect & Reconnect Synchronization (recover missed seq 3)
        await ws_b.disconnect()
        await ws_a1.send_json_to(
            {"type": "message.send", "conversation_id": conv_id, "content": "Missed while offline"}
        )
        _ack3 = await ws_a1.receive_json_from(timeout=2)
        _a2_3 = await ws_a2.receive_json_from(timeout=2)
        assert _ack3["message"]["seq_num"] == 3

        ws_b_reconnected = await _connect_ws(api_client, tok_b)
        try:
            await ws_b_reconnected.send_json_to(
                {"type": "conversation.sync", "conversation_id": conv_id, "after_seq": 2}
            )
            sync_ready = await ws_b_reconnected.receive_json_from(timeout=2)
            assert sync_ready["type"] == "connection.ready"
            assert [m["seq_num"] for m in sync_ready["messages"]] == [3]
            assert sync_ready["messages"][0]["content"] == "Missed while offline"
        finally:
            await ws_b_reconnected.disconnect()

        # 8. Edit, React, Delete-for-everyone over WS
        msg3_id = _ack3["message"]["id"]
        await ws_a1.send_json_to(
            {"type": "message.edit", "message_id": msg3_id, "content": "Updated offline note"}
        )
        upd_a1 = await ws_a1.receive_json_from(timeout=2)
        assert upd_a1["type"] == "message.updated"
        assert upd_a1["message"]["is_edited"] is True
        assert upd_a1["message"]["content"] == "Updated offline note"
        _upd_a2 = await ws_a2.receive_json_from(timeout=2)

        await ws_a1.send_json_to({"type": "message.react", "message_id": msg3_id, "emoji": "🔥"})
        rx_a1 = await ws_a1.receive_json_from(timeout=2)
        assert rx_a1["type"] == "message.reaction.updated"
        assert rx_a1["reactions"] == [{"emoji": "🔥", "count": 1, "reacted_by_me": True}]
        _rx_a2 = await ws_a2.receive_json_from(timeout=2)

        await ws_a1.send_json_to(
            {"type": "message.delete", "message_id": msg3_id, "scope": "everyone"}
        )
        del_a1 = await ws_a1.receive_json_from(timeout=2)
        assert del_a1["type"] == "message.deleted"
        assert del_a1["scope"] == "everyone"
        _del_a2 = await ws_a2.receive_json_from(timeout=2)

        # 9. Typing state clears automatically and notifies other session on sudden disconnect
        await ws_a1.send_json_to({"type": "message.typing", "conversation_id": conv_id})
        _a2_type_start = await ws_a2.receive_json_from(timeout=2)
        assert _a2_type_start["type"] == "typing.started"
        await ws_a1.disconnect()
        a2_type_stop = await ws_a2.receive_json_from(timeout=2)
        assert a2_type_stop["type"] == "typing.stopped"
        assert not await database_sync_to_async(
            lambda: is_typing_active_in_redis(conversation_id=conv_id, user_auth_user_id=str(uid_a))
        )()

        # 10. Typing throttle + REST fallback broadcast consistency over WS
        ws_b_t = await _connect_ws(api_client, tok_b)
        try:
            await ws_a2.send_json_to({"type": "message.typing", "conversation_id": conv_id})
            t_ev1 = await ws_b_t.receive_json_from(timeout=2)
            assert t_ev1["type"] == "typing.started"
            # Burst inside 2s throttle window does not fan out duplicate WS typing event
            await ws_a2.send_json_to({"type": "message.typing", "conversation_id": conv_id})
            assert await ws_b_t.receive_nothing(timeout=0.1) is True

            # REST POST /messages/ persists and fans out real-time message.created to peer
            rest_msg = await database_sync_to_async(api_client.post)(
                f"/api/v1/conversations/{conv_id}/messages/",
                {"content": "Via REST fallback"},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_a}",
            )
            assert rest_msg.status_code == 201
            # Drain optional typing.stopped before asserted message.created on B
            first_b = await ws_b_t.receive_json_from(timeout=2)
            if first_b["type"] == "typing.stopped":
                first_b = await ws_b_t.receive_json_from(timeout=2)
            assert first_b["type"] == "message.created"
            assert first_b["message"]["content"] == "Via REST fallback"
        finally:
            await ws_b_t.disconnect()
    finally:
        await ws_a1.disconnect()
        await ws_a2.disconnect()
        await ws_b.disconnect()
        await ws_c.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_local_inmemory_ws_latency_benchmark_and_rate_limit(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    """Measure local ASGI/SQLite send ACK + peer delivery timing and enforce WS burst cap."""
    uid_a, uid_b, _uid_c, conv_id = await _seed_user_pair()
    tok_a = jwt_keys["mint_token"](sub=str(uid_a), session_id=str(uuid.uuid4()))
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), session_id=str(uuid.uuid4()))

    ws_a = await _connect_ws(api_client, tok_a)
    ws_b = await _connect_ws(api_client, tok_b)
    ack_latencies_ms: list[float] = []
    try:
        # Warm 20-message sample
        for idx in range(20):
            start = time.perf_counter()
            await ws_a.send_json_to(
                {
                    "type": "message.send",
                    "conversation_id": conv_id,
                    "content": f"Latency sample {idx}",
                }
            )
            ack = await ws_a.receive_json_from(timeout=2)
            assert ack["type"] == "message.sent"
            ack_latencies_ms.append((time.perf_counter() - start) * 1000.0)
            delivered = await ws_b.receive_json_from(timeout=2)
            assert delivered["type"] == "message.created"

        ack_latencies_ms.sort()
        p95_ms = ack_latencies_ms[int(len(ack_latencies_ms) * 0.95) - 1]
        assert p95_ms < 500.0

        # Burst past 30/10s WS send limit triggers rate_limited error frame cleanly
        saw_rate_limit = False
        for idx in range(15):
            await ws_a.send_json_to(
                {
                    "type": "message.send",
                    "conversation_id": conv_id,
                    "content": f"Burst {idx}",
                }
            )
            frame = await ws_a.receive_json_from(timeout=2)
            if frame.get("type") == "error" and frame.get("code") == "rate_limited":
                saw_rate_limit = True
                break
        assert saw_rate_limit is True
    finally:
        await ws_a.disconnect()
        await ws_b.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_typing_indicator_ttl_auto_expires_without_database_writes(
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Typing state lives strictly in Redis with a 5s TTL and zero SQL writes."""
    uid_a, _uid_b, _uid_c, conv_id = await _seed_user_pair()
    base_clock = 10_000.0
    monkeypatch.setattr(time, "monotonic", lambda: base_clock)

    def _run_typing_cycle() -> tuple[bool, bool, bool, list[str]]:
        with CaptureQueriesContext(connection) as queries:
            should_emit_1 = set_typing_state_in_redis(
                conversation_id=conv_id,
                user_auth_user_id=str(uid_a),
            )
            should_emit_2 = set_typing_state_in_redis(
                conversation_id=conv_id,
                user_auth_user_id=str(uid_a),
            )
            active_now = is_typing_active_in_redis(
                conversation_id=conv_id,
                user_auth_user_id=str(uid_a),
            )
        sql_statements = [q["sql"] for q in queries]
        return should_emit_1, should_emit_2, active_now, sql_statements

    emit_1, emit_2, active_now, sqls = await database_sync_to_async(_run_typing_cycle)()
    assert emit_1 is True
    assert emit_2 is False  # throttled inside 2s window
    assert active_now is True
    assert sqls == []

    # Advance monotonic clock past TYPING_KEY_TTL_SECONDS (5s) -> auto-expires cleanly
    monkeypatch.setattr(
        time, "monotonic", lambda: base_clock + float(TYPING_KEY_TTL_SECONDS) + 0.25
    )
    active_after_ttl = await database_sync_to_async(
        lambda: is_typing_active_in_redis(
            conversation_id=conv_id,
            user_auth_user_id=str(uid_a),
        )
    )()
    assert active_after_ttl is False
