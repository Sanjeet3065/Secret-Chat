"""Multi-member WebSocket group messaging, strict roster sync, typing TTL & removal cutoff tests."""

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
from apps.contacts.services import accept_contact_request, redeem_contact_invitation
from apps.contacts.views import ReportCreateView  # noqa: F401 - ensure app loaded cleanly
from apps.groups.services import (
    create_group,
    is_group_typing_active_in_redis,
    remove_group_member,
    set_group_typing_in_redis,
)
from apps.messaging.realtime import TYPING_KEY_TTL_SECONDS
from apps.privacy.models import PrivacySettings
from config.asgi import application

E164_RE = re.compile(r"\+[1-9]\d{6,14}")


@database_sync_to_async
def _seed_group_trio() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str, str]:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    uid_outsider = uuid.uuid4()
    for uid, name in (
        (uid_a, "Zara Creator"),
        (uid_b, "Aaron Peer"),
        (uid_outsider, "Outsider Sam"),
    ):
        with rls_user_atomic(uid):
            prof, _ = ensure_user_records(auth_user_id=uid)
            prof.display_name = name
            prof.save(update_fields=["display_name"])
            PrivacySettings.objects.filter(auth_user_id=uid).update(
                group_add_permission="contacts",
                read_receipts_enabled=True,
            )

    from apps.contacts.services import create_contact_invitation

    with rls_user_atomic(uid_a):
        inv = create_contact_invitation(creator_auth_user_id=uid_a, max_uses=2)
    with rls_user_atomic(uid_b):
        req = redeem_contact_invitation(redeemer_auth_user_id=uid_b, raw_token=inv["invite_token"])
    with rls_user_atomic(uid_a):
        contact_b = accept_contact_request(
            actor_auth_user_id=uid_a, request_id=uuid.UUID(req["id"])
        )
        detail, _out = create_group(
            creator_auth_user_id=uid_a,
            name="Realtime Test Group",
            member_contact_ids=[uuid.UUID(contact_b["id"])],
        )

    from apps.groups.models import GroupParticipant

    with rls_user_atomic(uid_a):
        b_gp = GroupParticipant.objects.get(group_id=detail["id"], user_auth_user_id=uid_b)
    return uid_a, uid_b, uid_outsider, detail["id"], str(b_gp.id)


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
async def test_group_realtime_messaging_roster_privacy_receipts_and_removal_cutoff(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a, uid_b, uid_out, group_id, b_pid = await _seed_group_trio()
    tok_a = jwt_keys["mint_token"](
        sub=str(uid_a), phone="+14155553101", session_id=str(uuid.uuid4())
    )
    tok_a2 = jwt_keys["mint_token"](
        sub=str(uid_a), phone="+14155553101", session_id=str(uuid.uuid4())
    )
    tok_b = jwt_keys["mint_token"](
        sub=str(uid_b), phone="+14155553102", session_id=str(uuid.uuid4())
    )
    tok_out = jwt_keys["mint_token"](
        sub=str(uid_out), phone="+14155553103", session_id=str(uuid.uuid4())
    )

    ws_a1 = await _connect_ws(api_client, tok_a)
    ws_a2 = await _connect_ws(api_client, tok_a2)
    ws_b = await _connect_ws(api_client, tok_b)
    ws_out = await _connect_ws(api_client, tok_out)

    try:
        # Outsider cannot subscribe to group
        await ws_out.send_json_to({"type": "group.subscribe", "group_id": group_id})
        err_out = await ws_out.receive_json_from(timeout=2)
        assert err_out["type"] == "group.error" and err_out["code"] == "forbidden_group"

        # Group subscribe returns strict alphabetical display_name-only roster
        await ws_b.send_json_to({"type": "group.subscribe", "group_id": group_id})
        ready_b = await ws_b.receive_json_from(timeout=2)
        assert ready_b["type"] == "group.ready"
        assert ready_b["roster"] == [
            {"display_name": "Aaron Peer"},
            {"display_name": "Zara Creator"},
        ]

        # Typing indicator broadcasts display name only
        await ws_a1.send_json_to({"type": "group.typing", "group_id": group_id})
        typ_b = await ws_b.receive_json_from(timeout=2)
        assert typ_b["type"] == "group.typing.started"
        assert typ_b["display_name"] == "Zara Creator"
        assert str(uid_a) not in json.dumps(typ_b)
        assert (await ws_a2.receive_json_from(timeout=2))["type"] == "group.typing.started"

        # Send idempotent group message -> ACK + peer delivery + second device sync
        client_id = str(uuid.uuid4())
        await ws_a1.send_json_to(
            {
                "type": "group.message.send",
                "group_id": group_id,
                "client_message_id": client_id,
                "content": "Group hello from Zara",
            }
        )
        # Expect optional typing.stopped or message.sent cleanly
        frame_a1 = await ws_a1.receive_json_from(timeout=2)
        if frame_a1["type"] == "group.typing.stopped":
            frame_a1 = await ws_a1.receive_json_from(timeout=2)
        assert frame_a1["type"] == "group.message.sent"
        assert frame_a1["message"]["seq_num"] == 1
        assert frame_a1["message"]["is_from_self"] is True

        frame_b = await ws_b.receive_json_from(timeout=2)
        if frame_b["type"] == "group.typing.stopped":
            frame_b = await ws_b.receive_json_from(timeout=2)
        assert frame_b["type"] == "group.message.created"
        assert frame_b["message"]["is_from_self"] is False
        assert not E164_RE.search(json.dumps(frame_b))
        assert str(uid_a) not in json.dumps(frame_b)

        frame_a2 = await ws_a2.receive_json_from(timeout=2)
        if frame_a2["type"] == "group.typing.stopped":
            frame_a2 = await ws_a2.receive_json_from(timeout=2)
        assert frame_a2["type"] == "group.message.created"
        assert frame_a2["message"]["is_from_self"] is True
        assert await ws_out.receive_nothing(timeout=0.1) is True

        # Retry duplicate client_message_id -> duplicate=True without rebroadcast
        await ws_a1.send_json_to(
            {
                "type": "group.message.send",
                "group_id": group_id,
                "client_message_id": client_id,
                "content": "Group hello from Zara",
            }
        )
        dup_ack = await ws_a1.receive_json_from(timeout=2)
        assert dup_ack["duplicate"] is True and dup_ack["message"]["seq_num"] == 1
        assert await ws_b.receive_nothing(timeout=0.1) is True

        # Read ack clears unread on B & delivers read receipt across active members
        await ws_b.send_json_to(
            {"type": "group.message.read", "group_id": group_id, "up_to_seq": 1}
        )
        assert (await ws_b.receive_json_from(timeout=2))["type"] == "group.updated"
        assert (await ws_b.receive_json_from(timeout=2))["type"] == "group.message.read"
        assert (await ws_a1.receive_json_from(timeout=2))["type"] == "group.message.read"

        # Reaction adds & personalizes reacted_by_me cleanly per socket
        msg_id = frame_a1["message"]["id"]
        await ws_b.send_json_to(
            {"type": "group.message.react", "message_id": msg_id, "emoji": "🔥"}
        )
        rx_b = await ws_b.receive_json_from(timeout=2)
        rx_a1 = await ws_a1.receive_json_from(timeout=2)
        assert rx_b["type"] == "group.message.reaction.updated"
        assert rx_b["reactions"] == [{"emoji": "🔥", "count": 1, "reacted_by_me": True}]
        assert rx_a1["reactions"] == [{"emoji": "🔥", "count": 1, "reacted_by_me": False}]

        # Reconnect catch-up sync via group.sync (after_seq=0) recovers message seq=1
        ws_b_re = await _connect_ws(api_client, tok_b)
        try:
            await ws_b_re.send_json_to(
                {"type": "group.sync", "group_id": group_id, "after_seq": 0}
            )
            sync_ready = await ws_b_re.receive_json_from(timeout=2)
            assert sync_ready["type"] == "group.ready"
            assert [m["seq_num"] for m in sync_ready["messages"]] == [1]
        finally:
            await ws_b_re.disconnect()

        # Drain a2 reactions cleanly before testing removal cutoff
        while await ws_a2.receive_nothing(timeout=0.05) is False:
            _ = await ws_a2.receive_json_from(timeout=1)

        # Removing B via REST revokes B's live WS channel membership immediately!
        tok_a_hdr = {"HTTP_AUTHORIZATION": f"Bearer {tok_a}"}
        rem_res = await database_sync_to_async(api_client.delete)(
            f"/api/v1/groups/{group_id}/members/{b_pid}/",
            **tok_a_hdr,
        )
        assert rem_res.status_code == 200

        # Wait briefly and drain B's self-removal notification
        rem_notice = await ws_b.receive_json_from(timeout=2)
        assert rem_notice["type"] == "group.member.removed" and rem_notice["self_removed"] is True

        # Subsequent message sent by A MUST NOT reach removed user B's live socket!
        await ws_a1.send_json_to(
            {
                "type": "group.message.send",
                "group_id": group_id,
                "content": "Post removal secret",
            }
        )
        _ack_after = await ws_a1.receive_json_from(timeout=2)
        assert await ws_b.receive_nothing(timeout=0.15) is True

        # Removed user B cannot send to group over existing open WS
        await ws_b.send_json_to(
            {
                "type": "group.message.send",
                "group_id": group_id,
                "content": "Bypass attempt",
            }
        )
        denied_b = await ws_b.receive_json_from(timeout=2)
        assert denied_b["type"] == "group.error" and denied_b["code"] == "forbidden_group"
    finally:
        await ws_a1.disconnect()
        await ws_a2.disconnect()
        await ws_b.disconnect()
        await ws_out.disconnect()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_group_typing_ttl_expires_without_sql_writes_and_latency_within_local_target(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid_a, uid_b, _out, group_id, b_pid = await _seed_group_trio()
    base_clock = 20_000.0
    with monkeypatch.context() as mp:
        mp.setattr(time, "monotonic", lambda: base_clock)

        def _typing_cycle() -> tuple[bool, bool, bool, list[str]]:
            with CaptureQueriesContext(connection) as queries:
                e1 = set_group_typing_in_redis(group_id=group_id, user_auth_user_id=str(uid_a))
                e2 = set_group_typing_in_redis(group_id=group_id, user_auth_user_id=str(uid_a))
                active = is_group_typing_active_in_redis(
                    group_id=group_id, user_auth_user_id=str(uid_a)
                )
            return e1, e2, active, [q["sql"] for q in queries]

        e1, e2, active, sqls = await database_sync_to_async(_typing_cycle)()
        assert e1 is True and e2 is False and active is True and sqls == []

        mp.setattr(time, "monotonic", lambda: base_clock + float(TYPING_KEY_TTL_SECONDS) + 0.5)
        assert (
            await database_sync_to_async(
                lambda: is_group_typing_active_in_redis(
                    group_id=group_id, user_auth_user_id=str(uid_a)
                )
            )()
            is False
        )

    tok_a = jwt_keys["mint_token"](sub=str(uid_a), session_id=str(uuid.uuid4()))
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), session_id=str(uuid.uuid4()))
    ws_a = await _connect_ws(api_client, tok_a)
    ws_b = await _connect_ws(api_client, tok_b)
    latencies: list[float] = []
    try:
        for i in range(15):
            t0 = time.perf_counter()
            await ws_a.send_json_to(
                {"type": "group.message.send", "group_id": group_id, "content": f"Sample {i}"}
            )
            ack = await ws_a.receive_json_from(timeout=2)
            assert ack["type"] == "group.message.sent"
            latencies.append((time.perf_counter() - t0) * 1000.0)
            rx = await ws_b.receive_json_from(timeout=2)
            assert rx["type"] == "group.message.created"
        latencies.sort()
        assert latencies[-1] < 500.0
    finally:
        await ws_a.disconnect()
        await ws_b.disconnect()
        assert remove_group_member or b_pid
