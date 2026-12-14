"""Phase 09 tests: group audio calling lifecycle, LiveKit claims, privacy, RLS & WS signaling."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import json
import logging
import re
import time
import uuid
from datetime import timedelta
from pathlib import Path

import jwt
import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.services import ensure_user_records
from apps.calls.group_services import (
    end_group_call,
    initiate_group_call,
    join_group_call,
    leave_group_call,
)
from apps.calls.livekit_gateway import (
    CloudLiveKitGateway,
    InMemoryLiveKitGateway,
    LiveKitError,
    LiveKitUnavailableError,
    _is_livekit_not_found,
    override_livekit_gateway,
)
from apps.calls.models import AudioCall, AudioCallEvent, AudioCallParticipant, LiveKitPendingCleanup
from apps.calls.recovery import process_pending_livekit_cleanups
from apps.calls.services import CallConflictError, expire_overdue_calls
from apps.common.db_context import rls_user_atomic
from apps.common.logging import scrub_sensitive_text
from apps.contacts.models import ContactRelationship
from apps.contacts.services import block_user
from apps.groups.models import GroupConversation, GroupParticipant
from apps.groups.services import create_group, delete_group, remove_group_member
from apps.privacy.models import PrivacySettings
from config.asgi import application

E164_REGEX = re.compile(r"\+[1-9]\d{6,14}")
group_calls_rls_migration = importlib.import_module(
    "apps.calls.migrations.0005_group_calls_postgresql_rls"
)


def _setup_user(uid: uuid.UUID, display_name: str) -> None:
    with rls_user_atomic(uid, allow_identity_mapping=True):
        prof, _ = ensure_user_records(auth_user_id=uid)
        prof.display_name = display_name
        prof.save(update_fields=["display_name"])
        PrivacySettings.objects.filter(auth_user_id=uid).update(
            group_add_permission=PrivacySettings.GroupAddPermission.CONTACTS
        )


def _seed_mutual_contacts(owner: uuid.UUID, peers: list[uuid.UUID]) -> list[uuid.UUID]:
    rel_ids: list[uuid.UUID] = []
    for peer in peers:
        with rls_user_atomic(owner):
            rel, _ = ContactRelationship.objects.get_or_create(
                owner_auth_user_id=owner,
                contact_auth_user_id=peer,
            )
            rel_ids.append(rel.id)
        with rls_user_atomic(peer):
            ContactRelationship.objects.get_or_create(
                owner_auth_user_id=peer,
                contact_auth_user_id=owner,
            )
    return rel_ids


def _seed_group_with_members() -> (
    tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, str]
):
    alice = uuid.uuid4()
    bob = uuid.uuid4()
    charlie = uuid.uuid4()
    dave = uuid.uuid4()
    eve = uuid.uuid4()  # Outsider

    _setup_user(alice, "Alice Admin")
    _setup_user(bob, "Bob Member")
    _setup_user(charlie, "Charlie Member")
    _setup_user(dave, "Dave Member")
    _setup_user(eve, "Eve Outsider")

    rel_ids = _seed_mutual_contacts(alice, [bob, charlie, dave])

    with rls_user_atomic(alice):
        grp_dto, _ = create_group(
            creator_auth_user_id=alice,
            name="Core Architecture",
            member_contact_ids=rel_ids,
        )
    return alice, bob, charlie, dave, eve, grp_dto["id"]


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


def test_group_calls_rls_and_schema_sql() -> None:
    sql = group_calls_rls_migration.GROUP_CALLS_RLS_FORWARD_SQL
    assert "CREATE OR REPLACE FUNCTION public.can_access_audio_call(cid UUID)" in sql
    assert "SECURITY DEFINER" in sql
    assert "public.is_active_group_member(c.group_conversation_id)" in sql
    assert "REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM anon" in sql
    assert "REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM authenticated" in sql
    assert "CREATE POLICY rls_call_events_select ON public.call_events" in sql
    assert "CREATE POLICY rls_call_events_insert ON public.call_events" in sql
    assert "rls_call_events_update" not in sql
    assert "rls_call_events_delete" not in sql


@pytest.mark.django_db
def test_group_call_db_constraints() -> None:
    alice, bob, _c, _d, _e, group_id = _seed_group_with_members()
    grp = GroupConversation.objects.get(id=group_id)
    now = timezone.now()

    # Strict audio-only constraint cannot be bypassed for group calls
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AudioCall.objects.create(
                group_conversation=grp,
                call_scope=AudioCall.Scope.GROUP,
                media_mode="video",
                caller_auth_user_id=alice,
                callee_auth_user_id=None,
                max_participants=12,
                livekit_room_name="grp_invalid_video",
                status=AudioCall.Status.RINGING,
                initiated_at=now,
                ring_expires_at=now + timedelta(seconds=35),
            )

    # Group calls prohibit callee_auth_user_id and ceiling > 50
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AudioCall.objects.create(
                group_conversation=grp,
                call_scope=AudioCall.Scope.GROUP,
                media_mode=AudioCall.MediaMode.AUDIO_ONLY,
                caller_auth_user_id=alice,
                callee_auth_user_id=bob,
                max_participants=12,
                livekit_room_name="grp_invalid_callee",
                status=AudioCall.Status.RINGING,
                initiated_at=now,
                ring_expires_at=now + timedelta(seconds=35),
            )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AudioCall.objects.create(
                group_conversation=grp,
                call_scope=AudioCall.Scope.GROUP,
                media_mode=AudioCall.MediaMode.AUDIO_ONLY,
                caller_auth_user_id=alice,
                callee_auth_user_id=None,
                max_participants=51,
                livekit_room_name="grp_invalid_cap",
                status=AudioCall.Status.RINGING,
                initiated_at=now,
                ring_expires_at=now + timedelta(seconds=35),
            )

    # One active group call per group constraint
    AudioCall.objects.create(
        group_conversation=grp,
        call_scope=AudioCall.Scope.GROUP,
        media_mode=AudioCall.MediaMode.AUDIO_ONLY,
        caller_auth_user_id=alice,
        callee_auth_user_id=None,
        max_participants=12,
        livekit_room_name="grp_active_1",
        status=AudioCall.Status.ACTIVE,
        initiated_at=now,
        ring_expires_at=now + timedelta(seconds=35),
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AudioCall.objects.create(
                group_conversation=grp,
                call_scope=AudioCall.Scope.GROUP,
                media_mode=AudioCall.MediaMode.AUDIO_ONLY,
                caller_auth_user_id=bob,
                callee_auth_user_id=None,
                max_participants=12,
                livekit_room_name="grp_active_2",
                status=AudioCall.Status.RINGING,
                initiated_at=now,
                ring_expires_at=now + timedelta(seconds=35),
            )


@pytest.mark.django_db
def test_group_call_lifecycle_privacy_and_strict_jwt(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    settings: object,
) -> None:
    alice, bob, charlie, _dave, eve, group_id = _seed_group_with_members()
    tok_alice = jwt_keys["mint_token"](sub=str(alice), phone="+14155552001")
    tok_bob = jwt_keys["mint_token"](sub=str(bob), phone="+14155552002")
    tok_charlie = jwt_keys["mint_token"](sub=str(charlie), phone="+14155552003")
    tok_eve = jwt_keys["mint_token"](sub=str(eve), phone="+14155552005")

    unauth = api_client.post(f"/api/v1/groups/{group_id}/calls/", {}, format="json")
    assert unauth.status_code == 401
    assert api_client.get(f"/api/v1/groups/{group_id}/calls/active/").status_code == 401

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        # Outsider denied initiation & active query & history
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_eve}",
            ).status_code
            == 403
        )
        assert (
            api_client.get(
                f"/api/v1/groups/{group_id}/calls/active/",
                HTTP_AUTHORIZATION=f"Bearer {tok_eve}",
            ).status_code
            == 403
        )

        # Alice initiates group audio call idempotently
        res1 = api_client.post(
            f"/api/v1/groups/{group_id}/calls/",
            {"client_call_id": "grp-call-1"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_alice}",
        )
        assert res1.status_code == 201
        body1 = res1.json()
        call_id = body1["call"]["id"]
        assert body1["call"]["call_scope"] == "group"
        assert body1["call"]["group_id"] == group_id
        assert body1["call"]["group_name"] == "Core Architecture"
        assert body1["call"]["status"] == "ringing"
        assert body1["call"]["active_participant_count"] == 1
        assert body1["call"]["can_end_call"] is True
        assert body1["livekit"]["media_mode"] == "audio_only"
        assert body1["livekit"]["audio_only"] is True

        # Idempotent retry reuses same call ID
        res_retry = api_client.post(
            f"/api/v1/groups/{group_id}/calls/",
            {"client_call_id": "grp-call-1"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_alice}",
        )
        assert res_retry.status_code == 200
        assert res_retry.json()["call"]["id"] == call_id

        # Second active call in same group fails 409
        res_dup = api_client.post(
            f"/api/v1/groups/{group_id}/calls/",
            {"client_call_id": "grp-call-other"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
        )
        assert res_dup.status_code == 409

        # Verify strict audio-only JWT claims and zero identity leakage
        claims = jwt.decode(
            body1["livekit"]["token"],
            gw.api_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        video_grant = claims["video"]
        assert video_grant["roomJoin"] is True
        assert video_grant["roomCreate"] is False
        assert video_grant["roomAdmin"] is False
        assert video_grant["canPublish"] is True
        assert video_grant["canSubscribe"] is True
        assert video_grant["canPublishSources"] == ["microphone"]
        assert claims["sub"] != str(alice)
        assert E164_REGEX.search(json.dumps(claims)) is None
        assert E164_REGEX.search(json.dumps(body1)) is None

        # Room configured with group capacity ceiling (not hardcoded to 2)
        db_call = AudioCall.objects.get(id=call_id)
        assert gw.rooms[db_call.livekit_room_name]["max_participants"] == db_call.max_participants
        assert db_call.max_participants == settings.GROUP_AUDIO_CALL_MAX_PARTICIPANTS

        # Ordinary participant list privacy: display_name + state + is_self ONLY
        for p_item in body1["call"]["participants"]:
            assert set(p_item.keys()) == {"display_name", "state", "is_self"}

        # Outsider cannot join
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_eve}",
            ).status_code
            == 403
        )

        # Bob declines without ending call for Alice
        dec = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/decline/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
        )
        assert dec.status_code == 200
        assert AudioCall.objects.get(id=call_id).status == AudioCall.Status.RINGING

        # Charlie joins -> call becomes active with 2 joined participants
        join_c = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_charlie}",
        )
        assert join_c.status_code == 200
        c_body = join_c.json()
        assert c_body["call"]["status"] == "active"
        assert c_body["call"]["active_participant_count"] == 2
        assert c_body["call"]["can_end_call"] is False
        assert c_body["livekit"]["audio_only"] is True

        # Non-initiator non-admin Charlie CANNOT end call for everyone (403)
        forbid_end = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/end/",
            {"reason": "hangup"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_charlie}",
        )
        assert forbid_end.status_code == 403

        # Charlie leaves independently -> Alice stays active in room
        leave_c = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/leave/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_charlie}",
        )
        assert leave_c.status_code == 200
        assert leave_c.json()["call"]["status"] == "active"
        assert leave_c.json()["call"]["active_participant_count"] == 1
        assert len(gw.removed_participants) == 1

        # Charlie can rejoin active call using same ephemeral identity
        rejoin_c = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_charlie}",
        )
        assert rejoin_c.status_code == 200
        assert rejoin_c.json()["call"]["active_participant_count"] == 2
        assert (
            AudioCallParticipant.objects.filter(
                call_id=call_id, auth_user_id=charlie
            ).count()
            == 1
        )

        # Alice ends call for all
        end_a = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/end/",
            {"reason": "hangup"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_alice}",
        )
        assert end_a.status_code == 200
        assert end_a.json()["call"]["status"] == "ended"
        assert db_call.livekit_room_name in gw.deleted_rooms

        # History visible cleanly in both group and unified history without raw IDs/phones
        grp_hist = api_client.get(
            f"/api/v1/groups/{group_id}/calls/history/",
            HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
        )
        assert grp_hist.status_code == 200
        assert grp_hist.json()["results"][0]["id"] == call_id
        assert E164_REGEX.search(json.dumps(grp_hist.json())) is None


@pytest.mark.django_db
def test_group_call_capacity_ceiling_and_busy_lock(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    settings: object,
) -> None:
    settings.GROUP_AUDIO_CALL_MAX_PARTICIPANTS = 3
    alice, bob, charlie, dave, _eve, group_id = _seed_group_with_members()
    tok_dave = jwt_keys["mint_token"](sub=str(dave), phone="+14155552104")

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        with rls_user_atomic(alice):
            res = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            call_id = res["call"]["id"]
        with rls_user_atomic(bob):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )
        with rls_user_atomic(charlie):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )

        # 4th member Dave hits max capacity = 3 -> 409 Conflict
        cap_hit = api_client.post(
            f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_dave}",
        )
        assert cap_hit.status_code == 409

        # Bob cannot join another group call while actively joined in this one
        dave_rels = _seed_mutual_contacts(dave, [bob])
        with rls_user_atomic(dave):
            grp2, _ = create_group(
                creator_auth_user_id=dave,
                name="Second Room",
                member_contact_ids=dave_rels,
            )
            res2 = initiate_group_call(
                caller_auth_user_id=dave,
                group_id=uuid.UUID(grp2["id"]),
            )
        with pytest.raises(CallConflictError):
            with rls_user_atomic(bob):
                join_group_call(
                    group_id=uuid.UUID(grp2["id"]),
                    call_id=uuid.UUID(res2["call"]["id"]),
                    actor_auth_user_id=bob,
                )


@pytest.mark.django_db
def test_group_removal_delete_and_block_revocation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    alice, bob, charlie, _dave, _eve, group_id = _seed_group_with_members()
    tok_alice = jwt_keys["mint_token"](sub=str(alice), phone="+14155552201")
    tok_bob = jwt_keys["mint_token"](sub=str(bob), phone="+14155552202")
    tok_charlie = jwt_keys["mint_token"](sub=str(charlie), phone="+14155552203")

    bob_gp = GroupParticipant.objects.get(group_id=group_id, user_auth_user_id=bob)

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        with rls_user_atomic(alice):
            res = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            call_id = res["call"]["id"]
        with rls_user_atomic(bob):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )
        with rls_user_atomic(charlie):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )

        # Admin removes Bob during active group call
        rem = api_client.delete(
            f"/api/v1/groups/{group_id}/members/{bob_gp.id}/",
            HTTP_AUTHORIZATION=f"Bearer {tok_alice}",
        )
        assert rem.status_code == 200
        bob_call_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=bob)
        assert bob_call_part.state == AudioCallParticipant.State.REMOVED
        assert bob_call_part.is_active is False
        assert (
            AudioCall.objects.get(id=call_id).livekit_room_name,
            str(bob_call_part.livekit_identity),
        ) in gw.removed_participants

        # Bob loses access to token refresh, rejoin, active state, AND history immediately
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )
        assert (
            api_client.get(
                f"/api/v1/groups/{group_id}/calls/history/",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )
        assert (
            api_client.get(
                f"/api/v1/calls/{call_id}/",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )
        unified_hist = api_client.get(
            "/api/v1/calls/history/",
            HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
        )
        assert unified_hist.status_code == 200
        assert all(item["id"] != call_id for item in unified_hist.json()["results"])

        # Alice deletes group while Alice & Charlie are still connected -> call ends immediately
        del_res = api_client.delete(
            f"/api/v1/groups/{group_id}/",
            HTTP_AUTHORIZATION=f"Bearer {tok_alice}",
        )
        assert del_res.status_code == 200
        ended_call = AudioCall.objects.get(id=call_id)
        assert ended_call.status == AudioCall.Status.ENDED
        assert ended_call.end_reason == "group_deleted"
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_charlie}",
            ).status_code
            == 403
        )


@pytest.mark.django_db
def test_group_call_block_isolation_and_webhooks(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    alice, bob, charlie, dave, _eve, group_id = _seed_group_with_members()
    tok_alice = jwt_keys["mint_token"](sub=str(alice), phone="+14155552301")
    tok_bob = jwt_keys["mint_token"](sub=str(bob), phone="+14155552302")
    tok_dave = jwt_keys["mint_token"](sub=str(dave), phone="+14155552304")

    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        # Dave blocked Alice BEFORE group call -> Dave gets no invite/access on Alice's call
        dave_bob_alice = _seed_mutual_contacts(dave, [alice])
        with rls_user_atomic(dave):
            block_user(
                blocker_auth_user_id=dave,
                target_type="contact",
                target_id=dave_bob_alice[0],
            )

        with rls_user_atomic(alice):
            res = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            call_id = res["call"]["id"]
        assert not AudioCallParticipant.objects.filter(call_id=call_id, auth_user_id=dave).exists()
        assert (
            api_client.get(
                f"/api/v1/groups/{group_id}/calls/active/",
                HTTP_AUTHORIZATION=f"Bearer {tok_dave}",
            ).json()["active_call"]
            is None
        )
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_dave}",
            ).status_code
            == 403
        )

        # Bob & Charlie join cleanly
        with rls_user_atomic(bob):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )
        with rls_user_atomic(charlie):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )

        # Mid-call block: Alice blocks Bob -> Bob kicked without exposing "blocked"
        alice_bob_rel = ContactRelationship.objects.get(
            owner_auth_user_id=alice, contact_auth_user_id=bob
        )
        with rls_user_atomic(alice):
            blk = block_user(
                blocker_auth_user_id=alice,
                target_type="contact",
                target_id=alice_bob_rel.id,
            )
        assert blk["display_name"] == "Bob Member"
        bob_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=bob)
        assert bob_part.state == AudioCallParticipant.State.REMOVED
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )

        # Duplicate / valid LiveKit webhook idempotency & room_finished reconciliation
        db_call = AudioCall.objects.get(id=call_id)
        charlie_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=charlie)
        ev_join_payload = json.dumps(
            {
                "id": "lk_grp_ev_join_1",
                "event": "participant_joined",
                "room": {"name": db_call.livekit_room_name},
                "participant": {"identity": str(charlie_part.livekit_identity)},
                "createdAt": int(time.time()),
            }
        )
        wh1 = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=ev_join_payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, ev_join_payload),
        )
        assert wh1.status_code == 200
        assert wh1.json()["duplicate"] is False

        wh2 = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=ev_join_payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, ev_join_payload),
        )
        assert wh2.status_code == 200
        assert wh2.json()["duplicate"] is True

        # Removed Bob's late participant_joined webhook MUST NOT resurrect him
        late_bob_payload = json.dumps(
            {
                "id": "lk_grp_ev_bob_resurrect",
                "event": "participant_joined",
                "room": {"name": db_call.livekit_room_name},
                "participant": {"identity": str(bob_part.livekit_identity)},
                "createdAt": int(time.time()),
            }
        )
        resurrect = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=late_bob_payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, late_bob_payload),
        )
        assert resurrect.status_code == 200
        assert (
            AudioCallParticipant.objects.get(id=bob_part.id).state
            == AudioCallParticipant.State.REMOVED
        )

        # room_finished finalizes group call idempotently
        fin_payload = json.dumps(
            {
                "id": "lk_grp_room_fin_1",
                "event": "room_finished",
                "room": {"name": db_call.livekit_room_name},
                "createdAt": int(time.time()),
            }
        )
        fin = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=fin_payload,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, fin_payload),
        )
        assert fin.status_code == 200
        assert AudioCall.objects.get(id=call_id).status == AudioCall.Status.ENDED
        assert AudioCallEvent.objects.filter(external_event_id="lk_grp_room_fin_1").count() == 1

        # Expiry test: overdue ringing group call with zero second joiner -> MISSED
        with rls_user_atomic(alice):
            res_exp = initiate_group_call(
                caller_auth_user_id=alice,
                group_id=uuid.UUID(group_id),
            )
            exp_id = res_exp["call"]["id"]
        AudioCall.objects.filter(id=exp_id).update(
            ring_expires_at=timezone.now() - timedelta(seconds=5)
        )
        expire_res = expire_overdue_calls(filter_group_ids=[uuid.UUID(group_id)])
        assert expire_res["missed_count"] == 1
        assert AudioCall.objects.get(id=exp_id).status == AudioCall.Status.MISSED
        assert tok_alice  # lint silence helper


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_group_call_websocket_signaling_and_multi_device(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, bob, charlie, _dave, _eve, group_id = await database_sync_to_async(
        _seed_group_with_members
    )()
    tok_alice = jwt_keys["mint_token"](
        sub=str(alice), phone="+14155552401", session_id=str(uuid.uuid4())
    )
    tok_bob = jwt_keys["mint_token"](
        sub=str(bob), phone="+14155552402", session_id=str(uuid.uuid4())
    )
    tok_charlie = jwt_keys["mint_token"](
        sub=str(charlie), phone="+14155552403", session_id=str(uuid.uuid4())
    )

    async def _connect_ws(tok: str) -> WebsocketCommunicator:
        resp = await database_sync_to_async(api_client.post)(
            "/api/v1/ws/ticket/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok}",
            HTTP_ORIGIN="http://localhost:5173",
        )
        assert resp.status_code == 201
        comm = WebsocketCommunicator(
            application,
            "/ws/v1/connect/",
            headers=[(b"origin", b"http://localhost:5173")],
        )
        ok, _ = await comm.connect()
        assert ok is True
        await comm.send_json_to({"type": "auth.authenticate", "ticket": resp.json()["ticket"]})
        ready = await comm.receive_json_from(timeout=2)
        assert ready["type"] == "auth.ready"
        return comm

    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: gw)

    c_alice = await _connect_ws(tok_alice)
    c_bob_1 = await _connect_ws(tok_bob)
    c_bob_2 = await _connect_ws(tok_bob)
    c_charlie = await _connect_ws(tok_charlie)

    try:
        await c_alice.send_json_to({"type": "group_call.initiate", "group_id": group_id})
        ring_alice = await c_alice.receive_json_from(timeout=2)
        assert ring_alice["type"] == "group_call.ringing"
        assert ring_alice["livekit"]["audio_only"] is True
        call_id = ring_alice["call"]["id"]

        inc_bob_1 = await c_bob_1.receive_json_from(timeout=2)
        inc_bob_2 = await c_bob_2.receive_json_from(timeout=2)
        inc_charlie = await c_charlie.receive_json_from(timeout=2)
        assert inc_bob_1["type"] == "group_call.incoming"
        assert inc_bob_2["type"] == "group_call.incoming"
        assert inc_charlie["type"] == "group_call.incoming"
        assert "livekit" not in inc_bob_1
        assert E164_REGEX.search(json.dumps(inc_bob_1)) is None

        # Bob joins via Tab 1 -> Tab 1 gets token, Tab 2 gets participant_joined WITHOUT token
        await c_bob_1.send_json_to(
            {"type": "group_call.join", "group_id": group_id, "call_id": call_id}
        )
        got_bob_1_events = [
            await c_bob_1.receive_json_from(timeout=2),
            await c_bob_1.receive_json_from(timeout=2),
        ]
        joined_ev = next(e for e in got_bob_1_events if e["type"] == "group_call.joined")
        assert joined_ev["livekit"]["audio_only"] is True
        assert joined_ev["call"]["status"] == "active"

        tab2_update = await c_bob_2.receive_json_from(timeout=2)
        assert tab2_update["type"] == "group_call.participant_joined"
        assert "livekit" not in tab2_update
        assert tab2_update["call"]["my_participant_state"] == "joined"

        alice_update = await c_alice.receive_json_from(timeout=2)
        assert alice_update["type"] == "group_call.participant_joined"
        assert alice_update["call"]["active_participant_count"] == 2

        charlie_update = await c_charlie.receive_json_from(timeout=2)
        assert charlie_update["type"] == "group_call.participant_joined"
        assert charlie_update["call"]["active_participant_count"] == 2

        # Charlie declines without interrupting Alice/Bob
        await c_charlie.send_json_to(
            {"type": "group_call.decline", "group_id": group_id, "call_id": call_id}
        )
        dec_charlie = await c_charlie.receive_json_from(timeout=2)
        assert dec_charlie["type"] == "group_call.declined"

        # Leave cleanly
        await c_bob_1.send_json_to(
            {"type": "group_call.leave", "group_id": group_id, "call_id": call_id}
        )
    finally:
        for comm in (c_alice, c_bob_1, c_bob_2, c_charlie):
            await comm.disconnect()

    # Scrub helper redacts tokens & phone numbers safely
    sample_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJlcGhlbWVyYWwifQ.sig9876543210abc"
    scrubbed = scrub_sensitive_text(
        f"Bearer {sample_jwt} +14155552401 livekit_room_name=grp_secret"
    )
    assert "+14155552401" not in scrubbed
    assert sample_jwt not in scrubbed
    assert "grp_secret" not in scrubbed


async def _ws_ticket_connect(
    api_client: object, tok: str
) -> WebsocketCommunicator:
    resp = await database_sync_to_async(api_client.post)(
        "/api/v1/ws/ticket/",
        {},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok}",
        HTTP_ORIGIN="http://localhost:5173",
    )
    assert resp.status_code == 201
    comm = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    ok, _ = await comm.connect()
    assert ok is True
    await comm.send_json_to({"type": "auth.authenticate", "ticket": resp.json()["ticket"]})
    ready = await comm.receive_json_from(timeout=2)
    assert ready["type"] == "auth.ready"
    return comm


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_concurrent_group_initiation_and_delete_rollback(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, bob, _c, _d, _e, group_id = await database_sync_to_async(
        _seed_group_with_members
    )()
    tok_alice = jwt_keys["mint_token"](
        sub=str(alice), phone="+14155553101", session_id=str(uuid.uuid4())
    )
    tok_bob = jwt_keys["mint_token"](
        sub=str(bob), phone="+14155553102", session_id=str(uuid.uuid4())
    )

    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: gw)

    c_alice = await _ws_ticket_connect(api_client, tok_alice)
    c_bob = await _ws_ticket_connect(api_client, tok_bob)
    try:
        # Concurrent initiation race by two members in the same group
        await asyncio.gather(
            c_alice.send_json_to(
                {"type": "group_call.initiate", "group_id": group_id, "client_call_id": "race-a"}
            ),
            c_bob.send_json_to(
                {"type": "group_call.initiate", "group_id": group_id, "client_call_id": "race-b"}
            ),
        )
        ev_a = await c_alice.receive_json_from(timeout=3)
        ev_b = await c_bob.receive_json_from(timeout=3)
        # Winner receives group_call.ringing; loser receives call_conflict error
        first_types = [ev_a["type"], ev_b["type"]]
        assert "group_call.ringing" in first_types
        loser_comm = c_bob if ev_a["type"] == "group_call.ringing" else c_alice
        loser_ev = ev_b if ev_a["type"] == "group_call.ringing" else ev_a
        if loser_ev["type"] == "group_call.incoming":
            loser_ev = await loser_comm.receive_json_from(timeout=3)
        assert loser_ev["type"] == "error"
        assert loser_ev["code"] == "call_conflict"

        assert await database_sync_to_async(
            AudioCall.objects.filter(
                group_conversation_id=group_id, status__in=AudioCall.ACTIVE_STATUSES
            ).count
        )() == 1
        assert len(gw.rooms) == 1

        # End call cleanly before testing idempotent retry + failure rollback
        call_id = (ev_a if ev_a["type"] == "group_call.ringing" else ev_b)["call"]["id"]
        winner_uid = alice if ev_a["type"] == "group_call.ringing" else bob
        winner_cid = "race-a" if winner_uid == alice else "race-b"

        def _leave_and_retry() -> dict:
            with rls_user_atomic(winner_uid):
                leave_group_call(
                    group_id=uuid.UUID(group_id),
                    call_id=uuid.UUID(call_id),
                    actor_auth_user_id=winner_uid,
                )
                return initiate_group_call(
                    caller_auth_user_id=winner_uid,
                    group_id=uuid.UUID(group_id),
                    client_call_id=winner_cid,
                )

        with override_livekit_gateway(gw):
            retried = await database_sync_to_async(_leave_and_retry)()
        assert retried["created"] is False
        assert retried["livekit"] is None  # Stopped/cancelled call never re-mints token
    finally:
        await c_alice.disconnect()
        await c_bob.disconnect()

    # Rollback on token minting failure AND resilient cleanup even if delete_room fails
    class BrokenTokenAndDeleteGateway(InMemoryLiveKitGateway):
        def mint_participant_audio_token(self, **kwargs):  # type: ignore[override]
            raise LiveKitUnavailableError("Token signer temporarily down")

        def delete_room(self, *, room_name: str) -> None:
            raise LiveKitError("Transient delete failure")

    broken_gw = BrokenTokenAndDeleteGateway()
    before_calls = await database_sync_to_async(AudioCall.objects.count)()
    with override_livekit_gateway(broken_gw):
        monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: broken_gw)
        monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: broken_gw)

        def _fail_init() -> None:
            with rls_user_atomic(alice):
                initiate_group_call(
                    caller_auth_user_id=alice,
                    group_id=uuid.UUID(group_id),
                    client_call_id="rollback-fail-1",
                )

        with pytest.raises(LiveKitUnavailableError):
            await database_sync_to_async(_fail_init)()
    assert await database_sync_to_async(AudioCall.objects.count)() == before_calls

    # Concurrent / sequential group deletion blocks new initiation cleanly
    def _delete_grp_then_call() -> None:
        with rls_user_atomic(alice):
            delete_group(group_id=uuid.UUID(group_id), actor_auth_user_id=alice)
            initiate_group_call(caller_auth_user_id=bob, group_id=uuid.UUID(group_id))

    from django.core.exceptions import PermissionDenied

    with override_livekit_gateway(gw):
        with pytest.raises(PermissionDenied):
            await database_sync_to_async(_delete_grp_then_call)()


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_concurrent_join_capacity_idempotency_and_partial_token_failure(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    settings: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Set group max capacity = 2 -> initiator Alice + max 1 concurrent joiner!
    settings.GROUP_AUDIO_CALL_MAX_PARTICIPANTS = 2
    alice, bob, charlie, _d, _e, group_id = await database_sync_to_async(
        _seed_group_with_members
    )()
    tok_bob = jwt_keys["mint_token"](
        sub=str(bob), phone="+14155553202", session_id=str(uuid.uuid4())
    )
    tok_charlie = jwt_keys["mint_token"](
        sub=str(charlie), phone="+14155553203", session_id=str(uuid.uuid4())
    )

    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: gw)

    def _start() -> str:
        with override_livekit_gateway(gw), rls_user_atomic(alice):
            return str(
                initiate_group_call(
                    caller_auth_user_id=alice, group_id=uuid.UUID(group_id)
                )["call"]["id"]
            )

    call_id = await database_sync_to_async(_start)()

    # 1. Two users compete for the final seat (max_participants=2)
    c_bob = await _ws_ticket_connect(api_client, tok_bob)
    c_charlie = await _ws_ticket_connect(api_client, tok_charlie)
    try:
        await asyncio.gather(
            c_bob.send_json_to(
                {"type": "group_call.join", "group_id": group_id, "call_id": call_id}
            ),
            c_charlie.send_json_to(
                {"type": "group_call.join", "group_id": group_id, "call_id": call_id}
            ),
        )
        msg_b = await c_bob.receive_json_from(timeout=3)
        msg_c = await c_charlie.receive_json_from(timeout=3)
        all_msgs = [msg_b, msg_c]
        for comm in (c_bob, c_charlie):
            while not await comm.receive_nothing(timeout=0.2):
                all_msgs.append(await comm.receive_json_from(timeout=1))
        assert any(m["type"] == "group_call.joined" for m in all_msgs)
        err_msgs = [m for m in all_msgs if m["type"] == "error"]
        assert len(err_msgs) == 1
        assert err_msgs[0]["code"] == "call_conflict"
        assert (
            await database_sync_to_async(
                AudioCallParticipant.objects.filter(call_id=call_id, is_active=True).count
            )()
            == 2
        )

        # 2. Same user (winner) sends duplicate simultaneous joins -> stays 1 seat & same identity
        winner_part = await database_sync_to_async(
            lambda: AudioCallParticipant.objects.filter(
                call_id=call_id, is_active=True
            )
            .exclude(auth_user_id=alice)
            .get()
        )()
        winner_uid = winner_part.auth_user_id
        winner_comm = c_bob if winner_uid == bob else c_charlie
        orig_ident = winner_part.livekit_identity
        await asyncio.gather(
            winner_comm.send_json_to(
                {"type": "group_call.join", "group_id": group_id, "call_id": call_id}
            ),
            winner_comm.send_json_to(
                {"type": "group_call.join", "group_id": group_id, "call_id": call_id}
            ),
        )
        # Drain duplicate responses cleanly without cancelling consumer tasks
        for _ in range(4):
            if await winner_comm.receive_nothing(timeout=0.2):
                break
            await winner_comm.receive_json_from(timeout=1)
        assert (
            await database_sync_to_async(
                AudioCallParticipant.objects.filter(call_id=call_id, is_active=True).count
            )()
            == 2
        )
        assert (
            await database_sync_to_async(
                lambda: AudioCallParticipant.objects.get(
                    call_id=call_id, auth_user_id=winner_uid
                ).livekit_identity
            )()
            == orig_ident
        )
    finally:
        await c_bob.disconnect()
        await c_charlie.disconnect()

    # 3. Join partial failure: DB reservation runs then token issuance fails -> seat rolls back!
    class FailTokenGw(InMemoryLiveKitGateway):
        def mint_participant_audio_token(self, **kwargs):  # type: ignore[override]
            raise LiveKitUnavailableError("Token generation down during join")

    fail_gw = FailTokenGw()

    def _setup_cap3_and_fail_dave() -> None:
        settings.GROUP_AUDIO_CALL_MAX_PARTICIPANTS = 5
        AudioCall.objects.filter(id=call_id).update(max_participants=5)
        with override_livekit_gateway(fail_gw), rls_user_atomic(charlie):
            active_uids = set(
                AudioCallParticipant.objects.filter(
                    call_id=call_id, is_active=True
                ).values_list("auth_user_id", flat=True)
            )
            loser_uid = charlie if bob in active_uids else bob
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=loser_uid,
            )

    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: fail_gw)
    with pytest.raises(LiveKitUnavailableError):
        await database_sync_to_async(_setup_cap3_and_fail_dave)()
    # Still ONLY 2 active seats; failed token join left zero unauthorized active rows!
    assert (
        await database_sync_to_async(
            AudioCallParticipant.objects.filter(call_id=call_id, is_active=True).count
        )()
        == 2
    )


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_removal_vs_join_race_and_partial_livekit_eviction(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, bob, charlie, _d, _e, group_id = await database_sync_to_async(
        _seed_group_with_members
    )()
    tok_bob = jwt_keys["mint_token"](
        sub=str(bob), phone="+14155553302", session_id=str(uuid.uuid4())
    )
    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.livekit_gateway.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: gw)

    def _init() -> tuple[str, uuid.UUID]:
        with override_livekit_gateway(gw), rls_user_atomic(alice):
            res = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            bob_gp = GroupParticipant.objects.get(group_id=group_id, user_auth_user_id=bob)
            return str(res["call"]["id"]), bob_gp.id

    call_id, bob_gp_id = await database_sync_to_async(_init)()

    # Race: Alice removes Bob at the exact moment Bob tries to join via WS
    c_bob = await _ws_ticket_connect(api_client, tok_bob)
    try:
        def _remove_bob() -> None:
            with override_livekit_gateway(gw), rls_user_atomic(alice):
                remove_group_member(
                    group_id=uuid.UUID(group_id),
                    actor_auth_user_id=alice,
                    target_participant_id=bob_gp_id,
                )

        await asyncio.gather(
            database_sync_to_async(_remove_bob)(),
            c_bob.send_json_to(
                {"type": "group_call.join", "group_id": group_id, "call_id": call_id}
            ),
        )
        # Drain Bob WS frames cleanly without timeout cancellation
        for _ in range(3):
            if await c_bob.receive_nothing(timeout=0.2):
                break
            await c_bob.receive_json_from(timeout=1)

        # Regardless of race winner, Bob is now strictly locked out
        bob_part = await database_sync_to_async(AudioCallParticipant.objects.get)(
            call_id=call_id, auth_user_id=bob
        )
        assert bob_part.is_active is False
        assert bob_part.state in {
            AudioCallParticipant.State.REMOVED,
            AudioCallParticipant.State.LEFT,
        }
        assert (
            await database_sync_to_async(api_client.post)(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            )
        ).status_code == 403
        assert (
            await database_sync_to_async(api_client.post)(
                f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            )
        ).status_code == 403
    finally:
        await c_bob.disconnect()

    # Partial failure: remove Charlie & end call while LiveKit control calls raise errors
    class FailingRemoveGw(InMemoryLiveKitGateway):
        def remove_participant(self, *, room_name: str, identity: str) -> None:
            raise LiveKitUnavailableError("LiveKit control API unreachable")

        def delete_room(self, *, room_name: str) -> None:
            raise LiveKitError("LiveKit delete_room unreachable")

    def _partial_fail_revoke_and_end() -> None:
        with override_livekit_gateway(gw), rls_user_atomic(charlie):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )
        charlie_gp = GroupParticipant.objects.get(group_id=group_id, user_auth_user_id=charlie)
        bad_gw = FailingRemoveGw()
        with override_livekit_gateway(bad_gw), rls_user_atomic(alice):
            remove_group_member(
                group_id=uuid.UUID(group_id),
                actor_auth_user_id=alice,
                target_participant_id=charlie_gp.id,
            )
        # Alice ends call even though LiveKit delete_room also raises!
        with override_livekit_gateway(bad_gw), rls_user_atomic(alice):
            end_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=alice,
            )

    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: FailingRemoveGw())
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: FailingRemoveGw())
    await database_sync_to_async(_partial_fail_revoke_and_end)()

    assert await database_sync_to_async(
        AudioCallEvent.objects.filter(
            call_id=call_id, event_type="livekit_revocation_pending"
        ).exists
    )()
    assert await database_sync_to_async(
        AudioCallEvent.objects.filter(
            call_id=call_id, event_type="livekit_room_cleanup_pending"
        ).exists
    )()
    final_row = await database_sync_to_async(AudioCall.objects.get)(id=call_id)
    assert final_row.status == AudioCall.Status.ENDED


@pytest.mark.django_db
def test_group_webhook_exhaustive_ordering_and_terminal_protection(
    api_client: object,
    fake_redis: object,
) -> None:
    alice, bob, charlie, _d, _e, group_id = _seed_group_with_members()
    gw = InMemoryLiveKitGateway()
    with override_livekit_gateway(gw):
        with rls_user_atomic(alice):
            init = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            call_id = init["call"]["id"]
        with rls_user_atomic(bob):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )

        db_call = AudioCall.objects.get(id=call_id)
        bob_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=bob)
        charlie_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=charlie)
        # Anchor initial join 60s in the past so wall-clock timestamps follow real causality
        AudioCallParticipant.objects.filter(id=bob_part.id).update(
            joined_at=timezone.now() - timedelta(seconds=60)
        )
        t_now = int(time.time())

        def _post_hook(
            ev_id: str,
            ev_type: str,
            ident: str | None = None,
            ts: int | None = None,
        ) -> dict:
            body_obj: dict[str, object] = {
                "id": ev_id,
                "event": ev_type,
                "room": {"name": db_call.livekit_room_name},
            }
            if ident is not None:
                body_obj["participant"] = {"identity": ident}
            if ts is not None:
                body_obj["createdAt"] = ts
            raw = json.dumps(body_obj)
            res = api_client.post(
                "/api/v1/webhooks/livekit/",
                data=raw,
                content_type="application/json",
                HTTP_AUTHORIZATION=_sign_webhook_header(gw, raw),
            )
            assert res.status_code == 200
            return res.json()

        # 1. Duplicate participant_joined deduplicated
        h1 = _post_hook("wh-j1", "participant_joined", str(bob_part.livekit_identity), t_now - 50)
        h2 = _post_hook("wh-j1", "participant_joined", str(bob_part.livekit_identity), t_now - 50)
        assert h1["duplicate"] is False and h2["duplicate"] is True

        # 2. participant_left followed by delayed earlier participant_joined (no resurrection!)
        l1 = _post_hook("wh-l1", "participant_left", str(bob_part.livekit_identity), t_now - 30)
        l2 = _post_hook("wh-l1", "participant_left", str(bob_part.livekit_identity), t_now - 30)
        assert l1["duplicate"] is False and l2["duplicate"] is True
        bob_part.refresh_from_db()
        assert bob_part.state == AudioCallParticipant.State.LEFT
        assert bob_part.is_active is False
        # Still active because initiator Alice remains in call
        assert AudioCall.objects.get(id=call_id).status == AudioCall.Status.ACTIVE

        # Delayed join with earlier timestamp AND join without timestamp cannot resurrect LEFT Bob
        _post_hook("wh-j-old", "participant_joined", str(bob_part.livekit_identity), t_now - 40)
        _post_hook("wh-j-notime", "participant_joined", str(bob_part.livekit_identity), None)
        bob_part.refresh_from_db()
        assert bob_part.state == AudioCallParticipant.State.LEFT
        assert bob_part.is_active is False

        # 3. RINGING Charlie cannot be activated by spoofed webhook without calling join_group_call
        _post_hook(
            "wh-j-unauth",
            "participant_joined",
            str(charlie_part.livekit_identity),
            t_now - 25,
        )
        charlie_part.refresh_from_db()
        assert charlie_part.is_active is False
        assert charlie_part.state == AudioCallParticipant.State.RINGING

        # 4. Bob rejoins via Django at t=now -> delayed participant_left (-20s) stays ignored
        with rls_user_atomic(bob):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )
        bob_part.refresh_from_db()
        assert bob_part.state == AudioCallParticipant.State.JOINED
        assert bob_part.is_active is True
        _post_hook("wh-l-old", "participant_left", str(bob_part.livekit_identity), t_now - 20)
        bob_part.refresh_from_db()
        assert bob_part.state == AudioCallParticipant.State.JOINED
        assert bob_part.is_active is True

        # 5. room_finished twice -> duplicate: True, then delayed participant events -> ignored!
        rf1 = _post_hook("wh-rf-1", "room_finished", ts=t_now + 10)
        rf2 = _post_hook("wh-rf-1", "room_finished", ts=t_now + 10)
        assert rf1["duplicate"] is False and rf2["duplicate"] is True
        assert AudioCall.objects.get(id=call_id).status == AudioCall.Status.ENDED

        _post_hook(
            "wh-post-end-join",
            "participant_joined",
            str(bob_part.livekit_identity),
            t_now + 20,
        )
        assert AudioCall.objects.get(id=call_id).status == AudioCall.Status.ENDED

        # 6. Duplicate room_finished on RINGING group call -> missed + duplicate: True
        with rls_user_atomic(alice):
            c2 = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
        c2_obj = AudioCall.objects.get(id=c2["call"]["id"])
        raw_rf = json.dumps(
            {
                "id": "wh-rf-ring-1",
                "event": "room_finished",
                "room": {"name": c2_obj.livekit_room_name},
                "createdAt": t_now + 30,
            }
        )
        r_ring_1 = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=raw_rf,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, raw_rf),
        )
        r_ring_2 = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=raw_rf,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, raw_rf),
        )
        assert r_ring_1.json()["duplicate"] is False
        assert r_ring_2.json()["duplicate"] is True
        assert AudioCall.objects.get(id=c2_obj.id).status == AudioCall.Status.MISSED



@pytest.mark.django_db
def test_durable_livekit_revocation_recovery_backoff_exhaustion_and_restart(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    caplog: pytest.LogCaptureFixture,
) -> None:
    alice, bob, charlie, _d, _e, group_id = _seed_group_with_members()
    tok_bob = jwt_keys["mint_token"](
        sub=str(bob), phone="+14155554402", session_id=str(uuid.uuid4())
    )

    class FlakyLiveKitGateway(InMemoryLiveKitGateway):
        def __init__(self) -> None:
            super().__init__()
            self.fail_remove = False
            self.fail_delete = False

        def remove_participant(self, *, room_name: str, identity: str) -> None:
            if self.fail_remove:
                raise LiveKitUnavailableError("LiveKit remove_participant outage")
            super().remove_participant(room_name=room_name, identity=identity)

        def delete_room(self, *, room_name: str) -> None:
            if self.fail_delete:
                raise LiveKitUnavailableError("LiveKit delete_room outage")
            super().delete_room(room_name=room_name)

    gw = FlakyLiveKitGateway()
    with override_livekit_gateway(gw):
        with rls_user_atomic(alice):
            init = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            call_id = init["call"]["id"]
        with rls_user_atomic(bob):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )
        with rls_user_atomic(charlie):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )

        bob_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=bob)
        bob_gp = GroupParticipant.objects.get(group_id=group_id, user_auth_user_id=bob)

        # 1. Eviction failure persists durable LiveKitPendingCleanup & keeps Bob REMOVED
        gw.fail_remove = True
        with rls_user_atomic(alice):
            remove_group_member(
                group_id=uuid.UUID(group_id),
                actor_auth_user_id=alice,
                target_participant_id=bob_gp.id,
            )

        bob_part.refresh_from_db()
        assert bob_part.state == AudioCallParticipant.State.REMOVED
        assert bob_part.is_active is False

        pending_evict = LiveKitPendingCleanup.objects.get(
            call_id=call_id,
            operation_type=LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT,
            target_livekit_identity=bob_part.livekit_identity,
        )
        assert pending_evict.status == LiveKitPendingCleanup.Status.PENDING
        assert pending_evict.attempt_count == 1

        # Removed Bob remains strictly denied across token/join/connection/history while pending
        for method_call in (
            lambda: api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ),
            lambda: api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ),
            lambda: api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/connection/",
                {"connected": True},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ),
            lambda: api_client.get(
                f"/api/v1/groups/{group_id}/calls/history/",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ),
        ):
            assert method_call().status_code == 403

        # 2. Backoff prevents tight retry loops, then grows exponentially up to exhaustion alert
        t0 = pending_evict.last_attempt_at or timezone.now()
        early = process_pending_livekit_cleanups(now=t0 + timedelta(seconds=5), gateway=gw)
        assert early["attempted"] == 0

        pending_evict.max_attempts = 4
        pending_evict.save(update_fields=["max_attempts"])

        with caplog.at_level(logging.WARNING):
            res_retry2 = process_pending_livekit_cleanups(
                now=t0 + timedelta(seconds=20),
                gateway=gw,
            )
            assert res_retry2["rescheduled"] == 1
            pending_evict.refresh_from_db()
            assert pending_evict.attempt_count == 2
            assert pending_evict.status == LiveKitPendingCleanup.Status.PENDING
            delta_2 = (
                pending_evict.next_retry_at - (t0 + timedelta(seconds=20))
            ).total_seconds()
            assert delta_2 == pytest.approx(30.0, abs=1.0)

            res_retry3 = process_pending_livekit_cleanups(
                now=pending_evict.next_retry_at + timedelta(seconds=1),
                gateway=gw,
            )
            assert res_retry3["rescheduled"] == 1
            pending_evict.refresh_from_db()
            assert pending_evict.attempt_count == 3

            res_retry4 = process_pending_livekit_cleanups(
                now=pending_evict.next_retry_at + timedelta(seconds=1),
                gateway=gw,
            )
            assert res_retry4["exhausted"] == 1

        pending_evict.refresh_from_db()
        assert pending_evict.status == LiveKitPendingCleanup.Status.EXHAUSTED
        assert pending_evict.attempt_count == 4
        assert AudioCallEvent.objects.filter(
            call_id=call_id, event_type="livekit_cleanup_exhausted"
        ).exists()
        alert_logs = "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR)
        assert "ALERT: LiveKit cleanup exhausted" in alert_logs
        assert "+1415555" not in alert_logs
        assert pending_evict.target_room_name not in alert_logs

        # Bob still 403 even after exhaustion
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )

        # 3. Worker "restart" with pending Charlie leave & room deletion recovery
        charlie_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=charlie)
        with rls_user_atomic(charlie):
            leave_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )
        pending_charlie = LiveKitPendingCleanup.objects.get(
            call_id=call_id,
            operation_type=LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT,
            target_livekit_identity=charlie_part.livekit_identity,
        )
        assert pending_charlie.status == LiveKitPendingCleanup.Status.PENDING

        # Simulated recovery: gateway comes back up & management command drains queue cleanly
        gw.fail_remove = False
        gw.fail_delete = True
        with rls_user_atomic(alice):
            end_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=alice,
            )
        # During end_group_call, delete_room failed so Charlie + delete_room wait for retry.
        room_name = AudioCall.objects.get(id=call_id).livekit_room_name
        pending_room = LiveKitPendingCleanup.objects.get(
            call_id=call_id,
            operation_type=LiveKitPendingCleanup.OperationType.DELETE_ROOM,
            target_room_name=room_name,
        )
        assert pending_room.status == LiveKitPendingCleanup.Status.PENDING

        # Safety invariant: mismatched target_room_name MUST NOT delete the live call's room
        db_call = AudioCall.objects.get(id=call_id)
        mismatch_item = LiveKitPendingCleanup.objects.create(
            call=db_call,
            operation_type=LiveKitPendingCleanup.OperationType.DELETE_ROOM,
            target_room_name="wrong-other-room-name",
            status=LiveKitPendingCleanup.Status.PENDING,
            attempt_count=1,
            max_attempts=6,
            next_retry_at=timezone.now() - timedelta(seconds=5),
        )
        gw.fail_delete = False
        mismatch_res = process_pending_livekit_cleanups(force_due=True, gateway=gw)
        assert mismatch_res["skipped"] >= 1
        assert "wrong-other-room-name" not in gw.deleted_rooms
        mismatch_item.refresh_from_db()
        assert mismatch_item.status == LiveKitPendingCleanup.Status.RESOLVED
        assert mismatch_item.last_error_code == "room_mismatch_or_missing"

        # Wait: process_pending_livekit_cleanups(force_due=True) above also processed pending_room!
        # Verify room deleted once, pending resolved, & DB revocations preserved
        assert db_call.livekit_room_name in gw.deleted_rooms
        pending_room.refresh_from_db()
        pending_charlie.refresh_from_db()
        assert pending_room.status == LiveKitPendingCleanup.Status.RESOLVED
        assert pending_charlie.status == LiveKitPendingCleanup.Status.RESOLVED
        assert AudioCallEvent.objects.filter(
            call_id=call_id, event_type="livekit_cleanup_resolved"
        ).exists()
        bob_refreshed_part = AudioCallParticipant.objects.get(id=bob_part.id)
        assert bob_refreshed_part.state == AudioCallParticipant.State.REMOVED

        # Repeated management command execution causes zero duplicate side effects
        deleted_count_before = list(gw.deleted_rooms)
        removed_count_before = list(gw.removed_participants)
        call_command("recover_livekit_cleanups", "--force")
        call_command("cleanup_stale_calls")
        assert gw.deleted_rooms == deleted_count_before
        assert gw.removed_participants == removed_count_before

    # CloudLiveKitGateway distinguishes 404/not_found vs transport errors cleanly
    assert _is_livekit_not_found(RuntimeError("twirp error not_found: participant not found"))
    assert not _is_livekit_not_found(RuntimeError("503 upstream timeout"))
    assert hasattr(CloudLiveKitGateway, "remove_participant")


@pytest.mark.django_db
def test_removed_participant_unused_token_and_connected_sfu_exposure(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    alice, bob, charlie, _d, _e, group_id = _seed_group_with_members()
    tok_bob = jwt_keys["mint_token"](
        sub=str(bob), phone="+14155554499", session_id=str(uuid.uuid4())
    )

    class FailRemoveGateway(InMemoryLiveKitGateway):
        def __init__(self) -> None:
            super().__init__()
            self.fail_remove = False

        def remove_participant(self, *, room_name: str, identity: str) -> None:
            if self.fail_remove:
                raise LiveKitUnavailableError("SFU kick failed")
            super().remove_participant(room_name=room_name, identity=identity)

    gw = FailRemoveGateway()
    with override_livekit_gateway(gw):
        with rls_user_atomic(alice):
            init = initiate_group_call(caller_auth_user_id=alice, group_id=uuid.UUID(group_id))
            call_id = init["call"]["id"]
        with rls_user_atomic(charlie):
            join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=charlie,
            )
        with rls_user_atomic(bob):
            join_bob = join_group_call(
                group_id=uuid.UUID(group_id),
                call_id=uuid.UUID(call_id),
                actor_auth_user_id=bob,
            )

        # Verify minted LiveKit JWT strictly bounded (90s TTL, audio-only grants)
        lk_token = join_bob["livekit"]["token"]
        claims = jwt.decode(lk_token, gw.api_secret, algorithms=["HS256"])
        assert claims["exp"] - claims["nbf"] == 90
        assert claims["video"]["canPublish"] is True
        assert claims["video"]["canPublishSources"] == ["microphone"]
        assert claims["video"]["canPublishData"] is False

        bob_part = AudioCallParticipant.objects.get(call_id=call_id, auth_user_id=bob)
        bob_gp = GroupParticipant.objects.get(group_id=group_id, user_auth_user_id=bob)

        # Alice removes Bob BEFORE Bob connects to LiveKit (Bob holds unused <=90s token)
        with rls_user_atomic(alice):
            remove_group_member(
                group_id=uuid.UUID(group_id),
                actor_auth_user_id=alice,
                target_participant_id=bob_gp.id,
            )

        db_call = AudioCall.objects.get(id=call_id)
        gw.removed_participants.clear()

        # 1. Removed user connects with unused JWT -> webhook kicks immediately
        raw_join_ok = json.dumps(
            {
                "id": "wh-unused-token-1",
                "event": "participant_joined",
                "room": {"name": db_call.livekit_room_name},
                "participant": {"identity": str(bob_part.livekit_identity)},
                "createdAt": int(time.time()) + 5,
            }
        )
        res_ok = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=raw_join_ok,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, raw_join_ok),
        )
        assert res_ok.status_code == 200
        assert res_ok.json()["processed"] is True
        assert res_ok.json()["duplicate"] is False
        removed_tuple = (db_call.livekit_room_name, str(bob_part.livekit_identity))
        assert removed_tuple in gw.removed_participants
        bob_part.refresh_from_db()
        assert bob_part.state == AudioCallParticipant.State.REMOVED
        assert bob_part.is_active is False

        # 2. Webhook arrives during LiveKit outage -> durable pending retry recovers
        gw.fail_remove = True
        raw_join_fail = json.dumps(
            {
                "id": "wh-unused-token-2",
                "event": "participant_joined",
                "room": {"name": db_call.livekit_room_name},
                "participant": {"identity": str(bob_part.livekit_identity)},
                "createdAt": int(time.time()) + 8,
            }
        )
        res_fail = api_client.post(
            "/api/v1/webhooks/livekit/",
            data=raw_join_fail,
            content_type="application/json",
            HTTP_AUTHORIZATION=_sign_webhook_header(gw, raw_join_fail),
        )
        assert res_fail.status_code == 200
        assert res_fail.json()["processed"] is True
        assert res_fail.json()["duplicate"] is False
        pending = LiveKitPendingCleanup.objects.get(
            call=db_call,
            operation_type=LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT,
            target_livekit_identity=bob_part.livekit_identity,
            status=LiveKitPendingCleanup.Status.PENDING,
        )
        gw.removed_participants.clear()
        gw.fail_remove = False
        call_command("recover_livekit_cleanups", "--force")
        pending.refresh_from_db()
        assert pending.status == LiveKitPendingCleanup.Status.RESOLVED
        assert removed_tuple in gw.removed_participants

        # Backend refuses token refresh / rejoin / connection state updates
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/token/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )
        assert (
            api_client.post(
                f"/api/v1/groups/{group_id}/calls/{call_id}/join/",
                {},
                format="json",
                HTTP_AUTHORIZATION=f"Bearer {tok_bob}",
            ).status_code
            == 403
        )


def test_postgresql_0007_rls_security_definer_and_least_privilege_sql() -> None:
    hardening_mod = importlib.import_module(
        "apps.calls.migrations.0007_livekit_cleanup_rls_and_fn_hardening"
    )
    sql = hardening_mod.PHASE09_FINAL_RLS_FORWARD_SQL
    role_sql = Path("scripts/postgres_least_privilege_role.sql").read_text(encoding="utf-8")

    # 1. Queue table RLS & FORCE RLS without anon/authenticated exposure
    assert "ALTER TABLE public.call_pending_livekit_cleanups ENABLE ROW LEVEL SECURITY;" in sql
    assert "ALTER TABLE public.call_pending_livekit_cleanups FORCE ROW LEVEL SECURITY;" in sql
    assert "REVOKE ALL ON TABLE public.call_pending_livekit_cleanups FROM PUBLIC;" in sql
    assert (
        "CREATE POLICY rls_pending_lk_cleanups_worker "
        "ON public.call_pending_livekit_cleanups"
    ) in sql
    assert "pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on'" in sql

    # 2. SECURITY DEFINER functions use immutable pg_catalog, public search_path (no pg_temp)
    assert "SET search_path = pg_catalog, public\n" in sql
    assert "pg_temp" not in sql
    assert "pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on'" in sql
    assert "pg_catalog.current_setting('app.allow_call_webhook', true) = 'on'" in sql
    assert "g.is_deleted = FALSE" in sql
    assert "cp_rem.state = 'removed'" in sql

    # 3. Explicit PUBLIC/anon/authenticated revokes & least-privilege runtime grants
    for fn_sig in (
        "public.can_access_audio_call(UUID)",
        "public.is_active_group_member(UUID)",
        "public.is_active_group_admin(UUID)",
        "public.share_active_group_or_request(UUID)",
    ):
        assert f"REVOKE ALL ON FUNCTION {fn_sig} FROM PUBLIC;" in sql
        assert f"REVOKE ALL ON FUNCTION {fn_sig} FROM anon;" in sql
        assert f"REVOKE ALL ON FUNCTION {fn_sig} FROM authenticated;" in sql
        assert f"GRANT EXECUTE ON FUNCTION {fn_sig} TO pmp_app_runtime;" in sql
        assert f"REVOKE ALL ON FUNCTION {fn_sig} FROM PUBLIC;" in role_sql
        assert f"GRANT EXECUTE ON FUNCTION {fn_sig} TO pmp_app_runtime;" in role_sql

    assert "REVOKE CREATE ON SCHEMA public FROM pmp_app_runtime" in role_sql
    assert (
        "GRANT SELECT, INSERT, UPDATE ON TABLE\n"
        "    public.call_pending_livekit_cleanups\n"
        "TO pmp_app_runtime;"
    ) in role_sql
    assert "GRANT SELECT, INSERT ON TABLE\n    public.call_events\nTO pmp_app_runtime;" in role_sql
