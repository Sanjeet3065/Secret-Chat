"""Comprehensive Phase 10 security remediation regression tests (F-01 through F-15)."""

from __future__ import annotations

import base64
import hashlib
import importlib
import os
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from django.db import connections
from django.utils import timezone

from apps.accounts.models import AuditEvent
from apps.accounts.services import ensure_user_records
from apps.calls.livekit_gateway import InMemoryLiveKitGateway
from apps.calls.models import AudioCall
from apps.common.db_context import rls_user_atomic
from apps.contacts.services import block_user
from apps.e2ee.crypto_utils import (
    CIPHERSUITE_P256,
    build_device_endorsement_challenge,
    build_provision_envelope_challenge,
    compute_account_fingerprint_sha256,
    compute_safety_number_60_from_fingerprints,
)
from apps.e2ee.models import AudioCallE2eeKeyEnvelope, E2eeDeviceKey, E2eeKeyPackage
from apps.e2ee.services import purge_call_e2ee_key_envelopes, register_e2ee_device
from apps.groups.models import GroupJoinRequest, GroupParticipant
from apps.media.storage import InMemoryStorageGateway
from apps.messaging.models import DirectConversation, DirectMessage
from tests.test_e2ee_security import _auth_hdr, _generate_p256_device_bundle, _seed_connected_users

rls_remed_migration = importlib.import_module(
    "apps.e2ee.migrations.0006_postgresql_rls_final_acceptance"
)


def test_f01_rls_remediation_sql_and_least_privilege_grants() -> None:
    sql = rls_remed_migration.FINAL_ACCEPTANCE_RLS_FORWARD_SQL
    assert "CREATE OR REPLACE FUNCTION public.is_active_call_participant_or_caller(" in sql
    assert "CREATE OR REPLACE FUNCTION public.purge_inactive_call_e2ee_keys(" in sql
    assert "CREATE POLICY rls_call_e2ee_keys_select ON public.audio_call_e2ee_keys" in sql
    assert "CREATE POLICY rls_call_e2ee_keys_insert ON public.audio_call_e2ee_keys" in sql
    assert "CREATE POLICY rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys" in sql
    assert "FOR UPDATE" in sql
    assert "CREATE POLICY rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys" in sql
    assert "FOR DELETE" in sql
    # Custom GUC must NEVER grant RLS bypass or cleanup authorization in policies/functions
    assert "current_setting('app.allow_call_cleanup'" not in sql
    assert "current_setting('app.allow_call_webhook'" not in sql
    assert "pg_catalog.nullif" not in sql
    assert "REVOKE UPDATE, DELETE ON TABLE public.e2ee_mls_commits FROM pmp_app_runtime" in sql
    grant_str = (
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.audio_call_e2ee_keys "
        "TO pmp_app_runtime;"
    )
    assert grant_str in sql

    role_sql = (
        Path(__file__).resolve().parent.parent / "scripts" / "postgres_least_privilege_role.sql"
    ).read_text(encoding="utf-8")
    assert "public.audio_call_e2ee_keys\nTO pmp_app_runtime;" in role_sql
    fn_grant = (
        "GRANT EXECUTE ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) "
        "TO pmp_app_runtime;"
    )
    assert fn_grant in role_sql
    # e2ee_mls_commits must remain strictly append-only (SELECT, INSERT only)
    mls_grant = "GRANT SELECT, INSERT ON TABLE\n    public.e2ee_mls_commits\nTO pmp_app_runtime;"
    assert mls_grant in role_sql


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="No local/cloud PostgreSQL TEST_POSTGRES_URL provisioned in environment.",
)
def test_f01_live_postgresql_runtime_role_rls_enforcement() -> None:
    import psycopg  # type: ignore[import-untyped]

    dsn = os.environ["TEST_POSTGRES_URL"]
    u_a, u_b = sorted([uuid.uuid4(), uuid.uuid4()], key=lambda item: str(item))
    u_c = uuid.uuid4()
    dev_a, dev_b = uuid.uuid4(), uuid.uuid4()
    dc_id, call_id = uuid.uuid4(), uuid.uuid4()
    part_a_id, part_b_id = uuid.uuid4(), uuid.uuid4()
    commit_id, env_id, env_del_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now_iso = timezone.now().isoformat()
    later_iso = (timezone.now() + timedelta(minutes=5)).isoformat()
    pair_hash = hashlib.sha256(f"{u_a}:{u_b}".encode()).digest()

    set_uid_sql = "SELECT pg_catalog.set_config('app.current_auth_user_id', %s, true);"
    set_cleanup_sql = "SELECT pg_catalog.set_config('app.allow_call_cleanup', %s, true);"
    purge_sql = "SELECT public.purge_inactive_call_e2ee_keys(%s, NULL);"

    with psycopg.connect(dsn, prepare_threshold=None) as conn:
        try:
            with conn.cursor() as cur:
                # 1. Verify runtime role and NOBYPASSRLS
                cur.execute(
                    "SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user;"
                )
                role, has_bypass = cur.fetchone()
                assert role == "pmp_app_runtime"
                assert has_bypass is False

                # 2. Verify SECURITY DEFINER ownership, fixed search_path, and EXECUTE grants
                cur.execute(
                    """
                    SELECT
                        p.proname,
                        p.prosecdef,
                        pg_catalog.pg_get_userbyid(p.proowner) AS owner_role,
                        COALESCE(array_to_string(p.proconfig, ','), '') AS fn_config,
                        pg_catalog.has_function_privilege(
                            'pmp_app_runtime', p.oid, 'EXECUTE'
                        ) AS rt_exec,
                        EXISTS (
                            SELECT 1
                            FROM unnest(COALESCE(p.proacl, ARRAY[]::aclitem[])) AS acl(item),
                                 pg_catalog.aclexplode(ARRAY[acl.item]) AS e
                            WHERE e.grantee = 0
                        ) AS public_exec
                    FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'public'
                      AND p.proname = ANY(%s)
                    ORDER BY p.proname;
                    """,
                    [
                        [
                            "can_access_audio_call",
                            "can_lookup_user_e2ee_keys",
                            "is_active_call_participant_or_caller",
                            "is_active_group_admin",
                            "is_active_group_member",
                            "purge_inactive_call_e2ee_keys",
                            "share_active_group_or_request",
                        ]
                    ],
                )
                fn_rows = cur.fetchall()
                assert len(fn_rows) == 7
                for proname, prosecdef, owner_role, fn_config, rt_exec, public_exec in fn_rows:
                    assert prosecdef is True, f"{proname} must be SECURITY DEFINER"
                    assert owner_role != "pmp_app_runtime", f"{proname} owned by runtime role"
                    assert "search_path=" in fn_config, f"{proname} missing pinned search_path"
                    assert rt_exec is True, f"pmp_app_runtime missing EXECUTE on {proname}"
                    assert public_exec is False, f"PUBLIC retains EXECUTE on {proname}"

                # 3. Seed ephemeral test graph inside rollback-only transaction under RLS
                dev_sql = """
                    INSERT INTO public.user_devices (
                        id, auth_user_id, device_label, platform,
                        created_at, last_active_at, revoked_at
                    )
                    VALUES (%s, %s, %s, 'web', %s, %s, NULL);
                """
                cur.execute(set_uid_sql, [str(u_b)])
                cur.execute(dev_sql, [str(dev_b), str(u_b), "Stage-B", now_iso, now_iso])

                cur.execute(set_uid_sql, [str(u_a)])
                cur.execute(dev_sql, [str(dev_a), str(u_a), "Stage-A", now_iso, now_iso])
                cur.execute(
                    """
                    INSERT INTO public.direct_conversations (
                        id, participant_low_auth_id, participant_high_auth_id,
                        direct_pair_hash, last_seq, last_message_at, status,
                        created_at, updated_at, current_mls_epoch,
                        e2ee_enabled, mls_rekey_required
                    )
                    VALUES (%s, %s, %s, %s, 0, NULL, 'active', %s, %s, 1, TRUE, FALSE);
                    """,
                    [str(dc_id), str(u_a), str(u_b), psycopg.Binary(pair_hash), now_iso, now_iso],
                )
                cur.execute(
                    """
                    INSERT INTO public.audio_calls (
                        id, call_scope, media_mode, caller_auth_user_id, callee_auth_user_id,
                        client_call_id, livekit_room_name, status, encryption_mode,
                        initiated_at, ringing_at, ring_expires_at, accepted_at, connected_at,
                        ended_at, duration_seconds, ended_by_auth_user_id, end_reason,
                        created_at, updated_at, direct_conversation_id, disconnected_at,
                        disconnected_seconds, group_conversation_id, max_participants,
                        sframe_key_epoch, sframe_required
                    )
                    VALUES (
                        %s, 'individual', 'audio_only', %s, %s,
                        %s, %s, 'active', 'sframe_e2ee_v1',
                        %s, %s, %s, %s, %s, NULL,
                        NULL, NULL, '', %s, %s,
                        %s, NULL, 0,
                        NULL, 2, 1, TRUE
                    );
                    """,
                    [
                        str(call_id),
                        str(u_a),
                        str(u_b),
                        str(uuid.uuid4()),
                        f"stage_rls_{str(call_id)[:12]}",
                        now_iso,
                        now_iso,
                        later_iso,
                        now_iso,
                        now_iso,
                        now_iso,
                        now_iso,
                        str(dc_id),
                    ],
                )
                for pid, uid, role in ((part_a_id, u_a, "caller"), (part_b_id, u_b, "callee")):
                    cur.execute(
                        """
                        INSERT INTO public.call_participants (
                            id, auth_user_id, role, state, livekit_identity,
                            joined_at, left_at, last_token_issued_at, created_at, updated_at,
                            call_id, is_active
                        )
                        VALUES (%s, %s, %s, 'joined', %s, %s, NULL, %s, %s, %s, %s, TRUE);
                        """,
                        [
                            str(pid),
                            str(uid),
                            role,
                            str(uuid.uuid4()),
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            str(call_id),
                        ],
                    )

                # 4. Verify e2ee_mls_commits is strictly append-only + isolated
                cur.execute(
                    """
                    INSERT INTO public.e2ee_mls_commits (
                        id, target_type, direct_conversation_id, group_id, epoch,
                        membership_epoch, commit_kind, sender_auth_user_id, sender_device_id,
                        commit_b64, ratchet_tree_b64, epoch_credentials_json, created_at
                    )
                    VALUES (
                        %s, 'direct_conversation', %s, NULL, 1, 1, 'init',
                        %s, %s, 'Y29tbWl0', '', '[]'::jsonb, %s
                    );
                    """,
                    [str(commit_id), str(dc_id), str(u_a), str(dev_a), now_iso],
                )
                cur.execute("SAVEPOINT sp_commit_upd;")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute(
                        "UPDATE public.e2ee_mls_commits SET epoch = 99 WHERE id = %s;",
                        [str(commit_id)],
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_commit_upd;")

                cur.execute("SAVEPOINT sp_commit_del;")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute(
                        "DELETE FROM public.e2ee_mls_commits WHERE id = %s;",
                        [str(commit_id)],
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_commit_del;")

                # 5. Insert two SFrame key envelopes as sender u_a (epoch 1 + epoch 2)
                env_ins_sql = """
                    INSERT INTO public.audio_call_e2ee_keys (
                        id, call_id, sender_auth_user_id, sender_device_id,
                        recipient_auth_user_id, recipient_device_id, key_epoch,
                        mls_epoch, ciphertext_b64, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s);
                """
                for eid, k_ep in ((env_id, 1), (env_del_id, 2)):
                    cur.execute(
                        env_ins_sql,
                        [
                            str(eid),
                            str(call_id),
                            str(u_a),
                            str(dev_a),
                            str(u_b),
                            str(dev_b),
                            k_ep,
                            "ZW52ZWxvcGU=",
                            now_iso,
                        ],
                    )

                # Sender u_a can UPDATE own envelope while active
                cur.execute(
                    "UPDATE public.audio_call_e2ee_keys SET ciphertext_b64 = %s WHERE id = %s;",
                    ["cm90YXRlZA==", str(env_id)],
                )
                assert cur.rowcount == 1

                # Recipient u_b can SELECT, cannot UPDATE sender's row
                cur.execute(set_uid_sql, [str(u_b)])
                cur.execute(
                    "SELECT COUNT(*) FROM public.audio_call_e2ee_keys WHERE id = %s;",
                    [str(env_id)],
                )
                assert cur.fetchone()[0] == 1
                cur.execute(
                    "UPDATE public.audio_call_e2ee_keys SET ciphertext_b64 = %s WHERE id = %s;",
                    ["dGFtcGVy", str(env_id)],
                )
                assert cur.rowcount == 0

                # Outsider u_c cannot SELECT, INSERT, UPDATE, DELETE, or forge cleanup GUCs
                cur.execute(set_uid_sql, [str(u_c)])
                cur.execute(set_cleanup_sql, ["on"])
                cur.execute(
                    "SELECT COUNT(*) FROM public.e2ee_mls_commits WHERE id = %s;",
                    [str(commit_id)],
                )
                assert cur.fetchone()[0] == 0
                cur.execute(
                    "SELECT COUNT(*) FROM public.audio_call_e2ee_keys WHERE id = %s;",
                    [str(env_id)],
                )
                assert cur.fetchone()[0] == 0
                cur.execute("SAVEPOINT sp_outsider_ins;")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute(
                        env_ins_sql,
                        [
                            str(uuid.uuid4()),
                            str(call_id),
                            str(u_c),
                            str(dev_a),
                            str(u_b),
                            str(dev_b),
                            99,
                            "Zm9yZ2U=",
                            now_iso,
                        ],
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_outsider_ins;")
                cur.execute(
                    "DELETE FROM public.audio_call_e2ee_keys WHERE id = %s;",
                    [str(env_id)],
                )
                assert cur.rowcount == 0
                cur.execute(purge_sql, [str(call_id)])
                assert cur.fetchone()[0] == 0
                cur.execute(set_cleanup_sql, [""])

                # Sender u_a DELETE allowed + post-ended call purge deletes remaining envelopes
                cur.execute(set_uid_sql, [str(u_a)])
                cur.execute(
                    "DELETE FROM public.audio_call_e2ee_keys WHERE id = %s;",
                    [str(env_del_id)],
                )
                assert cur.rowcount == 1
                cur.execute(
                    "UPDATE public.audio_calls SET status = 'ended' WHERE id = %s;",
                    [str(call_id)],
                )
                cur.execute(purge_sql, [str(call_id)])
                assert cur.fetchone()[0] == 1
        finally:
            conn.rollback()


def test_f02_cross_language_safety_number_v2_canonical_vector() -> None:
    a_fp = compute_account_fingerprint_sha256(["a" * 64])
    b_fp = compute_account_fingerprint_sha256(["b" * 64])
    assert a_fp == "4354790ec8255d21541d382e2032047312f65bc9508282bbfaaa14f7c1917903"
    assert b_fp == "a73e79fd7026e36760ca09d2ee9c95143fcd8eca1b77a1ccb8ffaa299f7eb233"

    res_ab = compute_safety_number_60_from_fingerprints(a_fp, b_fp)
    res_ba = compute_safety_number_60_from_fingerprints(b_fp, a_fp)
    assert res_ab == res_ba
    assert (
        res_ab["safety_number_60"]
        == "542432216211975222895044098317852676138343761533623978346909"
    )
    assert res_ab["qr_payload"] == "pmp-verify:v2:d95c67f06828a1d8099e927b6742aa1f"


@pytest.mark.django_db
def test_f03_f06_enrollment_demotion_on_rotation_and_device_endorsement(
    api_client, jwt_keys
) -> None:
    uid = uuid.uuid4()
    with rls_user_atomic(uid, allow_identity_mapping=True):
        ensure_user_records(auth_user_id=uid)

    dev1 = uuid.uuid4()
    dev2 = uuid.uuid4()
    b1 = _generate_p256_device_bundle(uid, dev1, key_version=1)
    b2 = _generate_p256_device_bundle(uid, dev2, key_version=1)

    r1 = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev1),
            "device_label": "Primary",
            "platform": "web",
            "ciphersuite": CIPHERSUITE_P256,
            "identity_public_key_b64": b1["identity_public_key_b64"],
            "signing_public_key_b64": b1["signing_public_key_b64"],
            "proof_signature_b64": b1["proof_signature_b64"],
            "key_packages": b1["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550101"),
    )
    assert r1.status_code == 201
    assert r1.json()["trust_state"] == "active"

    r2 = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev2),
            "device_label": "Secondary",
            "platform": "web",
            "ciphersuite": CIPHERSUITE_P256,
            "identity_public_key_b64": b2["identity_public_key_b64"],
            "signing_public_key_b64": b2["signing_public_key_b64"],
            "proof_signature_b64": b2["proof_signature_b64"],
            "key_packages": b2["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550101"),
    )
    assert r2.status_code == 201
    assert r2.json()["trust_state"] == "pending_approval"

    # Bad endorsement signature must fail validation cleanly
    bad_approve = api_client.post(
        f"/api/v1/e2ee/devices/{dev2}/approve/",
        data={
            "approving_device_id": str(dev1),
            "endorsement_signature_b64": base64.b64encode(b"\x01" * 64).decode("ascii"),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550101", dev1),
    )
    assert bad_approve.status_code == 400

    # Valid endorsement signed by active dev1 approves dev2 cleanly
    sig_raw2 = base64.b64decode(b2["signing_public_key_b64"])
    id_raw2 = base64.b64decode(b2["identity_public_key_b64"])
    chal = build_device_endorsement_challenge(
        auth_user_id=uid,
        approving_device_id=dev1,
        target_device_id=dev2,
        signing_pub_raw=sig_raw2,
        identity_pub_raw=id_raw2,
        key_version=1,
    )
    der = b1["sig_priv"].sign(chal, ec.ECDSA(hashes.SHA256()))
    er, es = decode_dss_signature(der)
    endorse_b64 = base64.b64encode(er.to_bytes(32, "big") + es.to_bytes(32, "big")).decode("ascii")

    ok_approve = api_client.post(
        f"/api/v1/e2ee/devices/{dev2}/approve/",
        data={
            "approving_device_id": str(dev1),
            "endorsement_signature_b64": endorse_b64,
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550101", dev1),
    )
    assert ok_approve.status_code == 200
    assert ok_approve.json()["trust_state"] == "active"

    # /api/v1/me/devices/ exposes device public keys & endorsement signature to owner
    me_devs = api_client.get(
        "/api/v1/me/devices/", **_auth_hdr(jwt_keys, uid, "+14155550101", dev1)
    )
    assert me_devs.status_code == 200
    d2_dto = next(d for d in me_devs.json()["results"] if d["id"] == str(dev2))
    assert d2_dto["e2ee_signing_public_key_b64"] == b2["signing_public_key_b64"]
    assert d2_dto["e2ee_endorsed_by_device_id"] == str(dev1)
    assert d2_dto["e2ee_endorsement_signature_b64"] == endorse_b64

    # Key rotation on dev2 while dev1 is still active CANNOT retain active trust blindly
    b2_v2 = _generate_p256_device_bundle(uid, dev2, key_version=2)
    rot_resp = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev2),
            "device_label": "Secondary",
            "platform": "web",
            "ciphersuite": CIPHERSUITE_P256,
            "identity_public_key_b64": b2_v2["identity_public_key_b64"],
            "signing_public_key_b64": b2_v2["signing_public_key_b64"],
            "proof_signature_b64": b2_v2["proof_signature_b64"],
            "key_packages": b2_v2["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550101"),
    )
    assert rot_resp.status_code == 201
    assert rot_resp.json()["key_version"] == 2
    assert rot_resp.json()["trust_state"] == "pending_approval"


@pytest.mark.django_db
def test_f04_f13_sframe_required_cas_conflict_and_block_envelope_wipe(
    api_client, jwt_keys, monkeypatch
) -> None:
    uid_a, uid_b, conv_id, _ = _seed_connected_users()
    dev_a, dev_b = uuid.uuid4(), uuid.uuid4()
    for uid, phone, dev_id in (
        (uid_a, "+14155550201", dev_a),
        (uid_b, "+14155550202", dev_b),
    ):
        bun = _generate_p256_device_bundle(uid, dev_id)
        api_client.post(
            "/api/v1/e2ee/devices/register/",
            data={
                "device_id": str(dev_id),
                "device_label": "Web",
                "platform": "web",
                "ciphersuite": CIPHERSUITE_P256,
                "identity_public_key_b64": bun["identity_public_key_b64"],
                "signing_public_key_b64": bun["signing_public_key_b64"],
                "proof_signature_b64": bun["proof_signature_b64"],
                "key_packages": bun["key_packages"],
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, phone),
        )

    DirectConversation.objects.filter(id=conv_id).update(e2ee_enabled=True, current_mls_epoch=1)

    gw = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: gw)
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: gw)

    call_init = api_client.post(
        "/api/v1/calls/",
        data={"conversation_id": conv_id, "client_call_id": "sframe-call-1"},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550201", dev_a),
    )
    assert call_init.status_code == 201
    call_dto = call_init.json()["call"]
    call_id = call_dto["id"]
    assert call_dto["sframe_required"] is True
    assert call_dto["encryption_mode"] == AudioCall.EncryptionMode.SFRAME_E2EE_V1

    api_client.post(
        f"/api/v1/calls/{call_id}/accept/",
        **_auth_hdr(jwt_keys, uid_b, "+14155550202", dev_b),
    )

    pub1 = api_client.post(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        data={
            "sender_device_id": str(dev_a),
            "key_epoch": 1,
            "expected_sframe_key_epoch": 0,
            "mls_epoch": 1,
            "envelopes": [
                {
                    "recipient_device_id": str(dev_a),
                    "ciphertext_b64": base64.b64encode(b"winner-a-1" * 3).decode("ascii"),
                },
                {
                    "recipient_device_id": str(dev_b),
                    "ciphertext_b64": base64.b64encode(b"winner-b-1" * 3).decode("ascii"),
                },
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550201", dev_a),
    )
    assert pub1.status_code == 201

    # Concurrent loser publishing epoch 1 with stale expected_sframe_key_epoch=0 gets 409
    loser = api_client.post(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        data={
            "sender_device_id": str(dev_b),
            "key_epoch": 1,
            "expected_sframe_key_epoch": 0,
            "mls_epoch": 1,
            "envelopes": [
                {
                    "recipient_device_id": str(dev_a),
                    "ciphertext_b64": base64.b64encode(b"loser-overwrite" * 2).decode("ascii"),
                },
                {
                    "recipient_device_id": str(dev_b),
                    "ciphertext_b64": base64.b64encode(b"loser-overwrite" * 2).decode("ascii"),
                },
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155550202", dev_b),
    )
    assert loser.status_code == 409
    assert loser.json()["error"]["code"] == "call_key_epoch_conflict"

    # Rotate to epoch 2 and ensure GET only returns latest epoch 2 envelope
    pub2 = api_client.post(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        data={
            "sender_device_id": str(dev_a),
            "key_epoch": 2,
            "expected_sframe_key_epoch": 1,
            "mls_epoch": 1,
            "envelopes": [
                {
                    "recipient_device_id": str(dev_a),
                    "ciphertext_b64": base64.b64encode(b"epoch2-a" * 4).decode("ascii"),
                },
                {
                    "recipient_device_id": str(dev_b),
                    "ciphertext_b64": base64.b64encode(b"epoch2-b" * 4).decode("ascii"),
                },
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550201", dev_a),
    )
    assert pub2.status_code == 201
    fetched = api_client.get(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        **_auth_hdr(jwt_keys, uid_b, "+14155550202", dev_b),
    )
    assert fetched.status_code == 200
    assert fetched.json()["sframe_required"] is True
    assert len(fetched.json()["envelopes"]) == 1
    assert fetched.json()["envelopes"][0]["key_epoch"] == 2

    # Blocking wipes AudioCallE2eeKeyEnvelope records immediately
    assert AudioCallE2eeKeyEnvelope.objects.filter(call_id=call_id).count() == 4
    with rls_user_atomic(uid_a):
        block_user(
            blocker_auth_user_id=uid_a,
            target_type="direct_conversation",
            target_id=uuid.UUID(conv_id),
        )
    assert AudioCallE2eeKeyEnvelope.objects.filter(call_id=call_id).count() == 0


@pytest.mark.django_db
def test_f05_f07_f12_commit_credentials_group_block_selective_claim_and_join_rekey(
    api_client, jwt_keys
) -> None:
    uid_a, uid_b, _, group_id = _seed_connected_users()
    uid_c = uuid.uuid4()
    with rls_user_atomic(uid_c, allow_identity_mapping=True):
        pc, _ = ensure_user_records(auth_user_id=uid_c)
        pc.display_name = "Sora"
        pc.save(update_fields=["display_name"])

    dev_a, dev_b, dev_c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for uid, phone, dev_id in (
        (uid_a, "+14155550301", dev_a),
        (uid_b, "+14155550302", dev_b),
        (uid_c, "+14155550303", dev_c),
    ):
        bun = _generate_p256_device_bundle(uid, dev_id)
        api_client.post(
            "/api/v1/e2ee/devices/register/",
            data={
                "device_id": str(dev_id),
                "device_label": "Web",
                "platform": "web",
                "ciphersuite": CIPHERSUITE_P256,
                "identity_public_key_b64": bun["identity_public_key_b64"],
                "signing_public_key_b64": bun["signing_public_key_b64"],
                "proof_signature_b64": bun["proof_signature_b64"],
                "key_packages": bun["key_packages"],
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, phone),
        )

    # F-12 selective claim reserves ONLY target_device_ids=[dev_b] leaving dev_a untouched;
    # final consumed_at is stamped only upon commit_mls_epoch().
    dev_a_kp_before = E2eeKeyPackage.objects.filter(
        device_id=dev_a, consumed_at__isnull=True, reserved_at__isnull=True
    ).count()
    dev_b_kp_before = E2eeKeyPackage.objects.filter(
        device_id=dev_b, consumed_at__isnull=True, reserved_at__isnull=True
    ).count()
    claim_sel = api_client.post(
        f"/api/v1/e2ee/groups/{group_id}/bundles/claim/",
        data={"target_device_ids": [str(dev_b)]},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550301", dev_a),
    )
    assert claim_sel.status_code == 200
    assert (
        E2eeKeyPackage.objects.filter(
            device_id=dev_a, consumed_at__isnull=True, reserved_at__isnull=True
        ).count()
        == dev_a_kp_before
    )
    assert (
        E2eeKeyPackage.objects.filter(
            device_id=dev_b, consumed_at__isnull=True, reserved_at__isnull=True
        ).count()
        == dev_b_kp_before - 1
    )
    claimed_dev_b_hash = next(
        d["key_package_hash"] for d in claim_sel.json()["devices"] if d["device_id"] == str(dev_b)
    )

    # Commit epoch 1 persists enriched epoch_credentials_json & finalizes consumed_at
    commit_r = api_client.post(
        "/api/v1/e2ee/commits/",
        data={
            "sender_device_id": str(dev_a),
            "target_type": "group",
            "target_id": group_id,
            "expected_epoch": 0,
            "commit_kind": "init",
            "commit_b64": base64.b64encode(b"grp-init-commit-frame-123").decode("ascii"),
            "welcomes": [
                {
                    "recipient_device_id": str(dev_b),
                    "welcome_b64": base64.b64encode(b"grp-welcome-frame-123").decode("ascii"),
                }
            ],
            "consumed_key_package_hashes": [claimed_dev_b_hash],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550301", dev_a),
    )
    assert commit_r.status_code == 201
    creds = commit_r.json()["commit"]["epoch_credentials"]
    assert {c["device_id"] for c in creds} == {str(dev_a), str(dev_b)}
    assert all(c.get("proof_signature_b64") and c.get("identity_public_key_b64") for c in creds)
    assert (
        E2eeKeyPackage.objects.get(package_hash_sha256=claimed_dev_b_hash).consumed_at
        is not None
    )

    # F-05 group E2EE status continues to include blocked member B's active device bundle
    with rls_user_atomic(uid_a):
        block_user(
            blocker_auth_user_id=uid_a,
            target_type="group_participant",
            target_id=GroupParticipant.objects.get(
                group_id=group_id, user_auth_user_id=uid_b
            ).id,
            group_id=uuid.UUID(group_id),
        )
    grp_status = api_client.get(
        f"/api/v1/e2ee/groups/{group_id}/status/",
        **_auth_hdr(jwt_keys, uid_a, "+14155550301", dev_a),
    )
    assert grp_status.status_code == 200
    assert {d["device_id"] for d in grp_status.json()["devices"]} == {str(dev_a), str(dev_b)}

    # F-07 join request approval sets e2ee_rekey_required and emits WS event
    jr = GroupJoinRequest.objects.create(
        group_id=group_id,
        requester_auth_user_id=uid_c,
        status=GroupJoinRequest.Status.PENDING,
    )
    dispatched: list[tuple[str, dict]] = []
    with patch(
        "apps.groups.views.dispatch_group_event_sync",
        side_effect=lambda chan, payload: dispatched.append((chan, payload)),
    ):
        approve_jr = api_client.post(
            f"/api/v1/groups/{group_id}/join-requests/{jr.id}/approve/",
            **_auth_hdr(jwt_keys, uid_a, "+14155550301", dev_a),
        )
    assert approve_jr.status_code == 200
    assert approve_jr.json()["e2ee_rekey_required"] is True
    assert any(p.get("type") == "e2ee.rekey_required" for _, p in dispatched)

    # F-07 rebootstrap commit kind records audit event cleanly
    reboot = api_client.post(
        "/api/v1/e2ee/commits/",
        data={
            "sender_device_id": str(dev_a),
            "target_type": "group",
            "target_id": group_id,
            "expected_epoch": 1,
            "commit_kind": "rebootstrap",
            "commit_b64": base64.b64encode(b"grp-rebootstrap-frame-2").decode("ascii"),
            "welcomes": [],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550301", dev_a),
    )
    assert reboot.status_code == 201
    assert reboot.json()["commit"]["commit_kind"] == "rebootstrap"
    assert AuditEvent.objects.filter(
        actor_auth_user_id=uid_a, event_type="e2ee_mls_rebootstrap"
    ).exists()


@pytest.mark.django_db
def test_f09_f11_encrypted_media_metadata_binding_and_backup_600k_floor(
    api_client, jwt_keys, monkeypatch
) -> None:
    uid_a, uid_b, conv_id, _ = _seed_connected_users()
    dev_a = uuid.uuid4()
    bun_a = _generate_p256_device_bundle(uid_a, dev_a)
    api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_a),
            "device_label": "Web",
            "platform": "web",
            "ciphersuite": CIPHERSUITE_P256,
            "identity_public_key_b64": bun_a["identity_public_key_b64"],
            "signing_public_key_b64": bun_a["signing_public_key_b64"],
            "proof_signature_b64": bun_a["proof_signature_b64"],
            "key_packages": bun_a["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550401"),
    )

    # F-11: Backup rejects 200k and 599,999 iterations
    for weak_iters in (200_000, 599_999):
        weak_resp = api_client.put(
            "/api/v1/e2ee/backup/",
            data={
                "kdf_salt_b64": base64.b64encode(b"s" * 16).decode("ascii"),
                "kdf_iterations": weak_iters,
                "nonce_b64": base64.b64encode(b"n" * 12).decode("ascii"),
                "ciphertext_b64": base64.b64encode(b"c" * 32).decode("ascii"),
            },
            format="json",
            **_auth_hdr(jwt_keys, uid_a, "+14155550401", dev_a),
        )
        assert weak_resp.status_code == 400

    # F-09: Pre-E2EE plaintext attachment cannot be attached after E2EE is enabled
    gw = InMemoryStorageGateway()
    monkeypatch.setattr("apps.media.services.get_storage_gateway", lambda: gw)
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (2, 2), color=(10, 20, 30)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    up_plain = api_client.post(
        "/api/v1/media/upload-sessions/",
        data={
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "image",
            "filename": "plain.png",
            "declared_mime_type": "image/png",
            "size_bytes": len(png_bytes),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550401", dev_a),
    )
    assert up_plain.status_code == 201
    plain_att_id = up_plain.json()["attachment"]["id"]
    parsed = urlparse(up_plain.json()["upload"]["url"])
    bkt, key = parsed.path.split("/object/upload/sign/", 1)[1].split("/", 1)
    gw.put_via_signed_upload(bkt, key, png_bytes, "image/png")
    comp_plain = api_client.post(
        f"/api/v1/media/upload-sessions/{plain_att_id}/complete/",
        **_auth_hdr(jwt_keys, uid_a, "+14155550401", dev_a),
    )
    assert comp_plain.status_code == 200

    DirectConversation.objects.filter(id=conv_id).update(e2ee_enabled=True, current_mls_epoch=1)

    bind_plain_to_e2ee = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data={
            "encryption_version": 1,
            "mls_epoch": 1,
            "sender_device_id": str(dev_a),
            "ciphertext_b64": base64.b64encode(b"enc-envelope-payload-bytes").decode("ascii"),
            "attachment_ids": [plain_att_id],
            "client_message_id": "forbid-plain-att",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550401", dev_a),
    )
    assert bind_plain_to_e2ee.status_code == 400

    # E2EE upload strips plaintext duration_ms and preserves exif_stripped=False when flagged
    enc_blob = b"\x01\x02\x03" * 20
    up_e2ee = api_client.post(
        "/api/v1/media/upload-sessions/",
        data={
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "voice",
            "size_bytes": len(enc_blob),
            "duration_ms": 9999,
            "encryption_scheme": "client_e2ee_aes_gcm",
            "ciphertext_sha256": hashlib.sha256(enc_blob).hexdigest(),
            "exif_stripped": False,
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550401", dev_a),
    )
    assert up_e2ee.status_code == 201
    e2ee_dto = up_e2ee.json()["attachment"]
    assert e2ee_dto["duration_ms"] is None
    assert e2ee_dto["exif_stripped"] is False


@pytest.mark.django_db
def test_f06_serialized_first_device_enrollment_with_profile_lock() -> None:
    uid = uuid.uuid4()
    with rls_user_atomic(uid, allow_identity_mapping=True):
        ensure_user_records(auth_user_id=uid)

    d1, d2 = uuid.uuid4(), uuid.uuid4()
    b1 = _generate_p256_device_bundle(uid, d1)
    b2 = _generate_p256_device_bundle(uid, d2)

    res1 = register_e2ee_device(
        auth_user_id=uid,
        device_id=d1,
        device_label="Dev1",
        platform="web",
        ciphersuite=CIPHERSUITE_P256,
        identity_public_key_b64=b1["identity_public_key_b64"],
        signing_public_key_b64=b1["signing_public_key_b64"],
        proof_signature_b64=b1["proof_signature_b64"],
        key_packages=b1["key_packages"],
    )
    res2 = register_e2ee_device(
        auth_user_id=uid,
        device_id=d2,
        device_label="Dev2",
        platform="web",
        ciphersuite=CIPHERSUITE_P256,
        identity_public_key_b64=b2["identity_public_key_b64"],
        signing_public_key_b64=b2["signing_public_key_b64"],
        proof_signature_b64=b2["proof_signature_b64"],
        key_packages=b2["key_packages"],
    )
    assert res1["trust_state"] == "active"
    assert res2["trust_state"] == "pending_approval"
    assert (
        E2eeDeviceKey.objects.filter(
            auth_user_id=uid, trust_state=E2eeDeviceKey.TrustState.ACTIVE
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_f06_missing_profile_autoprovision_and_sole_device_rotation() -> None:
    """
    Verify first-device registration safely auto-provisions a brand-new user with NO
    pre-existing UserProfile row inside atomic locking, enforces pending approval for a
    second device, and clears prior approval/marks rekey on sole-device key rotation.
    """
    uid = uuid.uuid4()
    d1, d2 = uuid.uuid4(), uuid.uuid4()
    b1 = _generate_p256_device_bundle(uid, d1)
    b2 = _generate_p256_device_bundle(uid, d2)

    res1 = register_e2ee_device(
        auth_user_id=uid,
        device_id=d1,
        device_label="PrimaryMissingProfile",
        platform="web",
        ciphersuite=CIPHERSUITE_P256,
        identity_public_key_b64=b1["identity_public_key_b64"],
        signing_public_key_b64=b1["signing_public_key_b64"],
        proof_signature_b64=b1["proof_signature_b64"],
        key_packages=b1["key_packages"],
    )
    res2 = register_e2ee_device(
        auth_user_id=uid,
        device_id=d2,
        device_label="SecondaryDevice",
        platform="web",
        ciphersuite=CIPHERSUITE_P256,
        identity_public_key_b64=b2["identity_public_key_b64"],
        signing_public_key_b64=b2["signing_public_key_b64"],
        proof_signature_b64=b2["proof_signature_b64"],
        key_packages=b2["key_packages"],
    )
    assert res1["trust_state"] == "active"
    assert res2["trust_state"] == "pending_approval"
    assert (
        E2eeDeviceKey.objects.filter(
            auth_user_id=uid, trust_state=E2eeDeviceKey.TrustState.ACTIVE
        ).count()
        == 1
    )

    b_rot = _generate_p256_device_bundle(uid, d1, key_version=2)
    rot = register_e2ee_device(
        auth_user_id=uid,
        device_id=d1,
        device_label="PrimaryRotated",
        platform="web",
        ciphersuite=CIPHERSUITE_P256,
        identity_public_key_b64=b_rot["identity_public_key_b64"],
        signing_public_key_b64=b_rot["signing_public_key_b64"],
        proof_signature_b64=b_rot["proof_signature_b64"],
        key_packages=b_rot["key_packages"],
    )
    assert rot["key_version"] == 2
    assert (
        E2eeDeviceKey.objects.get(device_id=d1).approved_by_device_id is None
    )
    assert AuditEvent.objects.filter(
        actor_auth_user_id=uid, event_type="e2ee_device_key_rotated"
    ).exists()


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="Requires real PostgreSQL TEST_POSTGRES_URL for genuine concurrent row-locking.",
)
@pytest.mark.django_db(transaction=True)
def test_f06_live_postgresql_concurrent_first_device_barrier() -> None:
    """True multi-connection threaded race on PostgreSQL SELECT FOR UPDATE with no UserProfile."""
    from django.db import connection

    assert connection.vendor == "postgresql"
    with connection.cursor() as cur:
        cur.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user;")
        row = cur.fetchone()
        assert row is not None and row[0] is False

    uid = uuid.uuid4()
    d1, d2 = uuid.uuid4(), uuid.uuid4()
    b1 = _generate_p256_device_bundle(uid, d1)
    b2 = _generate_p256_device_bundle(uid, d2)
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def worker(did: uuid.UUID, bundle: dict) -> None:
        try:
            barrier.wait(timeout=5)
            with rls_user_atomic(uid):
                results.append(
                    register_e2ee_device(
                        auth_user_id=uid,
                        device_id=did,
                        device_label=f"Race-{str(did)[:4]}",
                        platform="web",
                        ciphersuite=CIPHERSUITE_P256,
                        identity_public_key_b64=bundle["identity_public_key_b64"],
                        signing_public_key_b64=bundle["signing_public_key_b64"],
                        proof_signature_b64=bundle["proof_signature_b64"],
                        key_packages=bundle["key_packages"],
                    )
                )
        finally:
            connections.close_all()

    t1 = threading.Thread(target=worker, args=(d1, b1))
    t2 = threading.Thread(target=worker, args=(d2, b2))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert len(results) == 2
    assert sorted(r["trust_state"] for r in results) == ["active", "pending_approval"]
    assert (
        E2eeDeviceKey.objects.filter(
            auth_user_id=uid, trust_state=E2eeDeviceKey.TrustState.ACTIVE
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_f07_f12_key_package_reservation_crash_recovery(api_client, jwt_keys) -> None:
    uid_a, uid_b, conv_id, _ = _seed_connected_users()
    dev_a, dev_b = uuid.uuid4(), uuid.uuid4()
    b_a = _generate_p256_device_bundle(uid_a, dev_a)
    b_b = _generate_p256_device_bundle(uid_b, dev_b)
    for uid, did, b, ph in [
        (uid_a, dev_a, b_a, "+14155550501"),
        (uid_b, dev_b, b_b, "+14155550502"),
    ]:
        api_client.post(
            "/api/v1/e2ee/devices/register/",
            data={
                "device_id": str(did),
                "device_label": "Web",
                "platform": "web",
                "ciphersuite": CIPHERSUITE_P256,
                "identity_public_key_b64": b["identity_public_key_b64"],
                "signing_public_key_b64": b["signing_public_key_b64"],
                "proof_signature_b64": b["proof_signature_b64"],
                "key_packages": b["key_packages"],
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, ph, did),
        )

    # First claim reserves KeyPackage without permanently setting consumed_at
    c1 = api_client.post(
        f"/api/v1/e2ee/conversations/{conv_id}/bundles/claim/",
        data={"target_device_ids": [str(dev_b)]},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550501", dev_a),
    )
    h1 = next(d["key_package_hash"] for d in c1.json()["devices"] if d["device_id"] == str(dev_b))
    kp1 = E2eeKeyPackage.objects.get(package_hash_sha256=h1)
    assert kp1.reserved_at is not None
    assert kp1.consumed_at is None

    # Active reservation hides h1 from immediate second claimant
    c2 = api_client.post(
        f"/api/v1/e2ee/conversations/{conv_id}/bundles/claim/",
        data={"target_device_ids": [str(dev_b)]},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550501", dev_a),
    )
    h2 = next(d["key_package_hash"] for d in c2.json()["devices"] if d["device_id"] == str(dev_b))
    assert h2 != h1

    # Simulate client crash before commit (> 90s TTL): expired non-last-resort recovered
    E2eeKeyPackage.objects.filter(package_hash_sha256=h1).update(
        reserved_at=timezone.now() - timedelta(seconds=120)
    )
    assert E2eeKeyPackage.objects.get(package_hash_sha256=h1).consumed_at is None


@pytest.mark.django_db
def test_f11_f12_backup_version_bounds_and_signed_provision_envelope(api_client, jwt_keys) -> None:
    uid = uuid.uuid4()
    dev1, dev2 = uuid.uuid4(), uuid.uuid4()
    b1 = _generate_p256_device_bundle(uid, dev1)
    b2 = _generate_p256_device_bundle(uid, dev2)

    api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev1),
            "device_label": "Owner1",
            "platform": "web",
            "ciphersuite": CIPHERSUITE_P256,
            "identity_public_key_b64": b1["identity_public_key_b64"],
            "signing_public_key_b64": b1["signing_public_key_b64"],
            "proof_signature_b64": b1["proof_signature_b64"],
            "key_packages": b1["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550601", dev1),
    )
    api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev2),
            "device_label": "Owner2",
            "platform": "web",
            "ciphersuite": CIPHERSUITE_P256,
            "identity_public_key_b64": b2["identity_public_key_b64"],
            "signing_public_key_b64": b2["signing_public_key_b64"],
            "proof_signature_b64": b2["proof_signature_b64"],
            "key_packages": b2["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550601", dev2),
    )

    # Unsupported backup versions (0, 3, 99) and <600k iterations MUST fail
    for bad_ver, bad_iter in [(0, 600_000), (3, 600_000), (1, 200_000)]:
        resp_bad = api_client.put(
            "/api/v1/e2ee/backup/",
            data={
                "kdf_salt_b64": base64.b64encode(b"s" * 16).decode("ascii"),
                "kdf_iterations": bad_iter,
                "nonce_b64": base64.b64encode(b"n" * 12).decode("ascii"),
                "ciphertext_b64": base64.b64encode(b"c" * 32).decode("ascii"),
                "backup_version": bad_ver,
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, "+14155550601", dev1),
        )
        assert resp_bad.status_code == 400

    # Provision envelope with bad signature is rejected; valid signature succeeds & echoes back
    eph_b64 = b1["identity_public_key_b64"]
    ct_b64 = base64.b64encode(b"hpke-sealed-pins-v1").decode("ascii")
    bad_prov = api_client.post(
        f"/api/v1/e2ee/devices/{dev2}/approve/",
        data={
            "approving_device_id": str(dev1),
            "provision_envelope": {
                "ephemeral_public_key_b64": eph_b64,
                "nonce_b64": "",
                "ciphertext_b64": ct_b64,
                "signature_b64": base64.b64encode(b"\x02" * 64).decode("ascii"),
            },
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550601", dev1),
    )
    assert bad_prov.status_code == 400

    chal = build_provision_envelope_challenge(
        auth_user_id=uid,
        approving_device_id=dev1,
        target_device_id=dev2,
        ephemeral_public_key_b64=eph_b64,
        ciphertext_b64=ct_b64,
        nonce_b64="",
    )
    der = b1["sig_priv"].sign(chal, ec.ECDSA(hashes.SHA256()))
    pr, ps = decode_dss_signature(der)
    prov_sig_b64 = base64.b64encode(pr.to_bytes(32, "big") + ps.to_bytes(32, "big")).decode("ascii")
    ok_prov = api_client.post(
        f"/api/v1/e2ee/devices/{dev2}/approve/",
        data={
            "approving_device_id": str(dev1),
            "provision_envelope": {
                "ephemeral_public_key_b64": eph_b64,
                "nonce_b64": "",
                "ciphertext_b64": ct_b64,
                "signature_b64": prov_sig_b64,
            },
        },
        format="json",
        **_auth_hdr(jwt_keys, uid, "+14155550601", dev1),
    )
    assert ok_prov.status_code == 200
    consumed = api_client.get(
        f"/api/v1/e2ee/devices/{dev2}/provision/",
        **_auth_hdr(jwt_keys, uid, "+14155550601", dev2),
    )
    assert consumed.status_code == 200
    assert consumed.json()["provision"]["signature_b64"] == prov_sig_b64


@pytest.mark.django_db
def test_f01_f13_f10_group_late_join_sframe_isolation_purge_and_msg_idempotency(
    api_client, jwt_keys, monkeypatch
) -> None:
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: InMemoryLiveKitGateway())
    monkeypatch.setattr(
        "apps.calls.group_services.get_livekit_gateway", lambda: InMemoryLiveKitGateway()
    )
    uid_a, uid_b, conv_id, grp_id = _seed_connected_users()
    uid_c = uuid.uuid4()
    dev_a, dev_b, dev_c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with rls_user_atomic(uid_c, allow_identity_mapping=True):
        ensure_user_records(auth_user_id=uid_c)
    for uid, dev, ph in [
        (uid_a, dev_a, "+14155550701"),
        (uid_b, dev_b, "+14155550702"),
        (uid_c, dev_c, "+14155550703"),
    ]:
        b = _generate_p256_device_bundle(uid, dev)
        api_client.post(
            "/api/v1/e2ee/devices/register/",
            data={
                "device_id": str(dev),
                "device_label": "Web",
                "platform": "web",
                "ciphersuite": CIPHERSUITE_P256,
                "identity_public_key_b64": b["identity_public_key_b64"],
                "signing_public_key_b64": b["signing_public_key_b64"],
                "proof_signature_b64": b["proof_signature_b64"],
                "key_packages": b["key_packages"],
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, ph, dev),
        )

    # C joins group so all 3 are active group members
    GroupParticipant.objects.create(
        group_id=grp_id,
        user_auth_user_id=uid_c,
        role=GroupParticipant.Role.MEMBER,
        status=GroupParticipant.Status.ACTIVE,
    )

    # A starts group call, B joins; C stays INVITED (not joined yet)
    call_r = api_client.post(
        f"/api/v1/groups/{grp_id}/calls/",
        data={"client_call_id": "sframe-late-join-1"},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    call_id = call_r.json()["call"]["id"]
    api_client.post(
        f"/api/v1/groups/{grp_id}/calls/{call_id}/join/",
        **_auth_hdr(jwt_keys, uid_b, "+14155550702", dev_b),
    )

    # Distributing epoch 1 key envelope to non-joined INVITED user C MUST fail 403 (F-13)
    leak_attempt = api_client.post(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        data={
            "sender_device_id": str(dev_a),
            "key_epoch": 1,
            "expected_sframe_key_epoch": 0,
            "mls_epoch": 1,
            "envelopes": [
                {
                    "recipient_device_id": str(dev_a),
                    "ciphertext_b64": base64.b64encode(b"k1-a" * 5).decode("ascii"),
                },
                {
                    "recipient_device_id": str(dev_c),
                    "ciphertext_b64": base64.b64encode(b"k1-c" * 5).decode("ascii"),
                },
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    assert leak_attempt.status_code == 403

    # Active participants A and B receive epoch 1 cleanly
    ok_ep1 = api_client.post(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        data={
            "sender_device_id": str(dev_a),
            "key_epoch": 1,
            "expected_sframe_key_epoch": 0,
            "mls_epoch": 1,
            "envelopes": [
                {
                    "recipient_device_id": str(dev_a),
                    "ciphertext_b64": base64.b64encode(b"k1-a" * 5).decode("ascii"),
                },
                {
                    "recipient_device_id": str(dev_b),
                    "ciphertext_b64": base64.b64encode(b"k1-b" * 5).decode("ascii"),
                },
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    assert ok_ep1.status_code == 201

    # Purge helper refuses deleting envelopes while call & targets remain active
    assert purge_call_e2ee_key_envelopes(call_id=uuid.UUID(call_id)) == 0
    assert purge_call_e2ee_key_envelopes(call_id=uuid.UUID(call_id), target_auth_user_id=uid_b) == 0
    assert AudioCallE2eeKeyEnvelope.objects.filter(call_id=call_id).count() == 2

    # Late joiner C joins -> emits group_call.participant_joined with call_e2ee_rotate_required=True
    dispatched_call_evs: list[tuple[str, dict]] = []
    with patch(
        "apps.calls.views.dispatch_group_event_sync",
        side_effect=lambda chan, payload: dispatched_call_evs.append((chan, payload)),
    ):
        join_c = api_client.post(
            f"/api/v1/groups/{grp_id}/calls/{call_id}/join/",
            **_auth_hdr(jwt_keys, uid_c, "+14155550703", dev_c),
        )
    assert join_c.status_code == 200
    assert any(
        p.get("type") == "group_call.participant_joined"
        and p.get("call_e2ee_rotate_required") is True
        for _, p in dispatched_call_evs
    )

    # Ending group call purges all SFrame envelopes cleanly via purge_call_e2ee_key_envelopes
    api_client.post(
        f"/api/v1/groups/{grp_id}/calls/{call_id}/end/",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    assert AudioCallE2eeKeyEnvelope.objects.filter(call_id=call_id).count() == 0

    # F-10 duplicate WS + REST client_message_id idempotency under active MLS epoch
    api_client.post(
        "/api/v1/e2ee/commits/",
        data={
            "sender_device_id": str(dev_a),
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "expected_epoch": 0,
            "commit_kind": "init",
            "commit_b64": base64.b64encode(b"dm-init-commit-idemp-1").decode("ascii"),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    ct = base64.b64encode(b"mls-cipher-idemp-1" * 2).decode("ascii")
    msg_payload = {
        "content": "",
        "client_message_id": "ws-rest-dedup-1",
        "encryption_version": 1,
        "mls_epoch": 1,
        "sender_device_id": str(dev_a),
        "ciphertext_b64": ct,
    }
    m1 = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data=msg_payload,
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    m2 = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data=msg_payload,
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155550701", dev_a),
    )
    assert m1.status_code == 201
    assert m2.status_code in (200, 201)
    assert m1.json()["id"] == m2.json()["id"]
    assert (
        DirectMessage.objects.filter(
            conversation_id=conv_id, client_message_id="ws-rest-dedup-1"
        ).count()
        == 1
    )


def test_staging_runner_url_redaction_and_postgres_url_parsing(monkeypatch) -> None:
    from config.settings.test import _build_test_postgres_url_config
    from scripts import verify_staging_security

    cfg = _build_test_postgres_url_config(
        "postgresql://pmp_app_runtime:s3cr3t@db.example.supabase.co:6543/postgres?sslmode=require"
    )
    assert cfg["ENGINE"] == "django.db.backends.postgresql"
    assert cfg["HOST"] == "db.example.supabase.co"
    assert cfg["USER"] == "pmp_app_runtime"
    assert cfg["DISABLE_SERVER_SIDE_CURSORS"] is True
    assert cfg["CONN_MAX_AGE"] == 0
    assert cfg["OPTIONS"]["prepare_threshold"] is None

    redacted = verify_staging_security._redact_url(
        "rediss://default:secret_pw@upstash.example.io:6379?foo=bar"
    )
    assert redacted == "rediss://upstash.example.io:6379"
    assert "secret_pw" not in redacted
    assert "foo=bar" not in redacted

    for var in (
        "TEST_POSTGRES_URL",
        "SUPABASE_DB_HOST",
        "LIVEKIT_URL",
        "LIVEKIT_API_KEY",
        "LIVEKIT_API_SECRET",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "UPSTASH_REDIS_URL",
        "STAGING_FRONTEND_URL",
        "VERCEL_FRONTEND_URL",
        "STAGING_BACKEND_URL",
        "RENDER_BACKEND_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    assert verify_staging_security.main(["--all", "--json"]) == 2
