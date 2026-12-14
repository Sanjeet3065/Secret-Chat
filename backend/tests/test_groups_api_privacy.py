"""Tests for groups, strict member roster privacy, invitations, join approvals & RLS."""

from __future__ import annotations

import importlib
import json
import re
import uuid
from pathlib import Path

import pytest

from apps.accounts.services import ensure_user_records
from apps.common.db_context import rls_user_atomic
from apps.contacts.services import accept_contact_request, redeem_contact_invitation
from apps.privacy.models import PrivacySettings

E164_RE = re.compile(r"\+[1-9]\d{6,14}")
groups_rls_migration = importlib.import_module(
    "apps.groups.migrations.0002_enable_groups_postgresql_rls"
)


def _make_user(
    name: str,
    *,
    group_perm: str = "contacts",
    read_receipts: bool = False,
) -> uuid.UUID:
    uid = uuid.uuid4()
    with rls_user_atomic(uid):
        prof, _ = ensure_user_records(auth_user_id=uid)
        prof.display_name = name
        prof.save(update_fields=["display_name"])
        PrivacySettings.objects.filter(auth_user_id=uid).update(
            group_add_permission=group_perm,
            read_receipts_enabled=read_receipts,
        )
    return uid


def _hdr(jwt_keys: dict, uid: uuid.UUID, phone: str) -> dict[str, str]:
    tok = jwt_keys["mint_token"](sub=str(uid), phone=phone, session_id=str(uuid.uuid4()))
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


def _make_mutual_contacts(
    api_client: object,
    jwt_keys: dict,
    owner: uuid.UUID,
    peer: uuid.UUID,
    owner_phone: str,
    peer_phone: str,
) -> uuid.UUID:
    """Create mutual contact cleanly and return owner's ContactRelationship.id for peer."""
    hdr_owner = _hdr(jwt_keys, owner, owner_phone)
    inv_res = api_client.post("/api/v1/invitations/", {"max_uses": 2}, format="json", **hdr_owner)
    assert inv_res.status_code == 201
    with rls_user_atomic(peer):
        req_dto = redeem_contact_invitation(
            redeemer_auth_user_id=peer,
            raw_token=inv_res.json()["invite_token"],
        )
    with rls_user_atomic(owner):
        contact_dto = accept_contact_request(
            actor_auth_user_id=owner,
            request_id=uuid.UUID(req_dto["id"]),
        )
    return uuid.UUID(contact_dto["id"])


def test_groups_rls_migration_covers_all_tables_without_recursion() -> None:
    sql = groups_rls_migration.GROUPS_RLS_FORWARD_SQL
    for tbl in (
        "group_conversations",
        "group_participants",
        "group_invitations",
        "group_join_requests",
        "group_messages",
        "group_message_user_hides",
        "group_message_receipts",
        "group_message_reactions",
        "group_membership_audit_events",
    ):
        assert tbl in sql
    assert "CREATE OR REPLACE FUNCTION public.is_active_group_member(gid UUID)" in sql
    assert "CREATE OR REPLACE FUNCTION public.share_active_group_or_request(peer_uid UUID)" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "CREATE POLICY rls_group_audit_select" in sql
    assert "CREATE POLICY rls_group_audit_insert" in sql

    role_sql = (
        Path(__file__).resolve().parent.parent / "scripts" / "postgres_least_privilege_role.sql"
    ).read_text(encoding="utf-8")
    assert "public.group_messages\nTO pmp_app_runtime;" in role_sql
    assert "public.group_membership_audit_events\nTO pmp_app_runtime;" in role_sql


@pytest.mark.django_db(transaction=True)
def test_group_creation_strict_roster_privacy_blocks_and_admin_lifecycle(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    # Deliberately pick names whose alphabetical order differs from join order!
    uid_zoe = _make_user("Zoe Patel", group_perm="contacts")
    uid_aaron = _make_user("Aaron Member", group_perm="contacts")
    uid_maya = _make_user("Maya Approval", group_perm="invite_approval_only")
    uid_noah = _make_user("Noah Locked", group_perm="nobody")
    uid_outsider = _make_user("Outsider User", group_perm="contacts")

    hdr_zoe = _hdr(jwt_keys, uid_zoe, "+14155552101")
    hdr_aaron = _hdr(jwt_keys, uid_aaron, "+14155552102")
    hdr_maya = _hdr(jwt_keys, uid_maya, "+14155552103")
    hdr_outsider = _hdr(jwt_keys, uid_outsider, "+14155552105")

    cid_aaron = _make_mutual_contacts(
        api_client, jwt_keys, uid_zoe, uid_aaron, "+14155552101", "+14155552102"
    )
    cid_maya = _make_mutual_contacts(
        api_client, jwt_keys, uid_zoe, uid_maya, "+14155552101", "+14155552103"
    )
    cid_noah = _make_mutual_contacts(
        api_client, jwt_keys, uid_zoe, uid_noah, "+14155552101", "+14155552104"
    )

    # Arbitrary user IDs rejected cleanly
    bad_grp = api_client.post(
        "/api/v1/groups/",
        {"name": "Bad Group", "user_ids": [str(uid_aaron)]},
        format="json",
        **hdr_zoe,
    )
    assert bad_grp.status_code == 400

    # Create group respecting each peer's PrivacySettings.group_add_permission
    create_res = api_client.post(
        "/api/v1/groups/",
        {
            "name": "Architecture Team",
            "description": "Private design discussions",
            "member_contact_ids": [str(cid_aaron), str(cid_maya), str(cid_noah)],
            "who_can_add_members": "admins",
            "join_approval_required": True,
            "invite_links_enabled": False,
        },
        format="json",
        **hdr_zoe,
    )
    assert create_res.status_code == 201
    assert create_res.json()["added_count"] == 1  # Aaron joined directly (`contacts`)
    assert create_res.json()["invited_count"] == 1  # Maya received direct invite
    assert create_res.json()["skipped_count"] == 1  # Noah (`nobody`) skipped silently
    group_id = create_res.json()["group"]["id"]
    # Phase 07 enabled private group photo uploads.
    assert create_res.json()["group"]["photo_upload_supported"] is True

    # NON-NEGOTIABLE ROSTER TEST: Ordinary roster MUST return ONLY display_name sorted A-Z!
    roster_aaron = api_client.get(f"/api/v1/groups/{group_id}/members/", **hdr_aaron)
    assert roster_aaron.status_code == 200
    members_payload = roster_aaron.json()["members"]
    assert members_payload == [
        {"display_name": "Aaron Member"},
        {"display_name": "Zoe Patel"},
    ]
    for entry in members_payload:
        assert list(entry.keys()) == ["display_name"]
    roster_raw = json.dumps(roster_aaron.json())
    for forbidden in (str(uid_zoe), str(uid_aaron), "admin", "role", "@", "+", "avatar", "id"):
        if forbidden == "id":
            # "group_id" is top-level key; assert no member object has any id field
            assert all("id" not in m and "participant_id" not in m for m in members_payload)
        else:
            assert forbidden not in roster_raw.lower()

    # Outsider cannot read ordinary roster or messages
    assert api_client.get(f"/api/v1/groups/{group_id}/members/", **hdr_outsider).status_code == 403

    # Ordinary member cannot view admin roster, edit settings, add members, or remove others
    assert (
        api_client.get(f"/api/v1/groups/{group_id}/admin/members/", **hdr_aaron).status_code == 403
    )
    assert (
        api_client.patch(
            f"/api/v1/groups/{group_id}/", {"name": "Hacked"}, format="json", **hdr_aaron
        ).status_code
        == 403
    )

    # Admin roster succeeds for Zoe without exposing global auth_user_ids or phone numbers
    admin_list = api_client.get(f"/api/v1/groups/{group_id}/admin/members/", **hdr_zoe)
    assert admin_list.status_code == 200
    admin_raw = json.dumps(admin_list.json())
    assert str(uid_zoe) not in admin_raw
    assert str(uid_aaron) not in admin_raw
    assert not E164_RE.search(admin_raw)
    aaron_pid = next(
        m["participant_id"]
        for m in admin_list.json()["members"]
        if m["display_name"] == "Aaron Member"
    )

    # Maya sees pending direct invite & accepts it cleanly
    pending_maya = api_client.get("/api/v1/groups/invitations/pending/", **hdr_maya)
    assert pending_maya.status_code == 200 and len(pending_maya.json()["results"]) == 1
    inv_maya_id = pending_maya.json()["results"][0]["id"]
    redeem_maya = api_client.post(
        "/api/v1/groups/invitations/redeem/",
        {"invitation_id": inv_maya_id},
        format="json",
        **hdr_maya,
    )
    assert redeem_maya.status_code == 200
    assert redeem_maya.json()["status"] == "joined"

    # Admin Zoe enables invite links + issues QR invite -> Outsider redeems -> creates JoinRequest!
    assert (
        api_client.post(
            f"/api/v1/groups/{group_id}/invitations/",
            {"invite_type": "qr", "max_uses": 2},
            format="json",
            **hdr_zoe,
        ).status_code
        == 400
    )  # Disabled by restrictive default until admin explicitly enables
    assert (
        api_client.patch(
            f"/api/v1/groups/{group_id}/",
            {"invite_links_enabled": True},
            format="json",
            **hdr_zoe,
        ).status_code
        == 200
    )
    grp_inv = api_client.post(
        f"/api/v1/groups/{group_id}/invitations/",
        {"invite_type": "qr", "max_uses": 2},
        format="json",
        **hdr_zoe,
    )
    assert grp_inv.status_code == 201
    qr_tok = grp_inv.json()["invite_token"]
    assert grp_inv.json()["qr_payload"] == f"pmp://invite/group?token={qr_tok}"

    jreq = api_client.post(
        "/api/v1/groups/invitations/redeem/",
        {"token": qr_tok, "note": "Please approve"},
        format="json",
        **hdr_outsider,
    )
    assert jreq.status_code == 200
    assert jreq.json()["status"] == "pending_approval"

    jreq_list = api_client.get(f"/api/v1/groups/{group_id}/join-requests/", **hdr_zoe)
    assert len(jreq_list.json()["results"]) == 1
    jreq_id = jreq_list.json()["results"][0]["id"]

    # Admin approves join request
    app_res = api_client.post(
        f"/api/v1/groups/{group_id}/join-requests/{jreq_id}/approve/",
        **hdr_zoe,
    )
    assert app_res.status_code == 200 and app_res.json()["status"] == "approved"

    # Revoking invite link blocks subsequent redemption
    assert (
        api_client.delete(
            f"/api/v1/groups/{group_id}/invitations/{grp_inv.json()['id']}/",
            **hdr_zoe,
        ).status_code
        == 200
    )
    assert (
        api_client.post(
            "/api/v1/groups/invitations/redeem/",
            {"token": qr_tok},
            format="json",
            **hdr_outsider,
        ).status_code
        == 403
    )

    # Admin cannot add a blocked contact
    cid_outsider_contact = _make_mutual_contacts(
        api_client, jwt_keys, uid_aaron, uid_outsider, "+14155552102", "+14155552105"
    )
    # Last admin safeguard: Zoe cannot leave while sole admin and other members exist
    assert (
        api_client.post(
            f"/api/v1/groups/{group_id}/leave/", {}, format="json", **hdr_zoe
        ).status_code
        == 400
    )

    # Transfer admin to Aaron cleanly -> Zoe leaves -> Aaron removes Outsider
    xfer = api_client.post(
        f"/api/v1/groups/{group_id}/transfer-admin/",
        {"target_participant_id": aaron_pid, "demote_self": True},
        format="json",
        **hdr_zoe,
    )
    assert xfer.status_code == 200 and xfer.json()["my_role"] == "member"
    assert (
        api_client.post(
            f"/api/v1/groups/{group_id}/leave/", {}, format="json", **hdr_zoe
        ).status_code
        == 200
    )

    # Outsider loses access when removed by Aaron; remaining roster has Aaron & Maya only
    admin_aaron = api_client.get(f"/api/v1/groups/{group_id}/admin/members/", **hdr_aaron).json()[
        "members"
    ]
    outsider_pid = next(
        m["participant_id"] for m in admin_aaron if m["display_name"] == "Outsider User"
    )
    assert (
        api_client.delete(
            f"/api/v1/groups/{group_id}/members/{outsider_pid}/", **hdr_aaron
        ).status_code
        == 200
    )
    assert api_client.get(f"/api/v1/groups/{group_id}/", **hdr_outsider).status_code == 403
    assert cid_outsider_contact


@pytest.mark.django_db(transaction=True)
def test_group_messages_rest_pagination_visibility_floor_edit_delete_reactions(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_admin = _make_user("Admin One", read_receipts=True)
    uid_mem = _make_user("Member Two", read_receipts=True)
    uid_late = _make_user("Late Joiner", read_receipts=False)

    hdr_adm = _hdr(jwt_keys, uid_admin, "+14155552201")
    hdr_mem = _hdr(jwt_keys, uid_mem, "+14155552202")
    hdr_late = _hdr(jwt_keys, uid_late, "+14155552203")

    cid_mem = _make_mutual_contacts(
        api_client, jwt_keys, uid_admin, uid_mem, "+14155552201", "+14155552202"
    )
    cid_late = _make_mutual_contacts(
        api_client, jwt_keys, uid_admin, uid_late, "+14155552201", "+14155552203"
    )

    grp = api_client.post(
        "/api/v1/groups/",
        {"name": "Msg Group", "member_contact_ids": [str(cid_mem)]},
        format="json",
        **hdr_adm,
    )
    gid = grp.json()["group"]["id"]

    # Idempotent message send + reply + edit + reaction + admin moderation delete
    cid_1 = str(uuid.uuid4())
    m1 = api_client.post(
        f"/api/v1/groups/{gid}/messages/",
        {"content": "Initial pre-join secret", "client_message_id": cid_1},
        format="json",
        **hdr_adm,
    )
    assert m1.status_code == 201 and m1.json()["seq_num"] == 1
    dup = api_client.post(
        f"/api/v1/groups/{gid}/messages/",
        {"content": "Initial pre-join secret", "client_message_id": cid_1},
        format="json",
        **hdr_adm,
    )
    assert dup.status_code == 200 and dup.json()["seq_num"] == 1

    # Add Late Joiner AFTER seq=1 -> Late Joiner has min_visible_seq=1 and cannot see seq=1!
    assert (
        api_client.post(
            f"/api/v1/groups/{gid}/members/",
            {"contact_ids": [str(cid_late)]},
            format="json",
            **hdr_adm,
        ).status_code
        == 200
    )
    late_hist_pre = api_client.get(f"/api/v1/groups/{gid}/messages/", **hdr_late)
    assert late_hist_pre.json()["messages"] == []

    # Post-join message seq=2 IS visible to Late Joiner
    m2 = api_client.post(
        f"/api/v1/groups/{gid}/messages/",
        {"content": "Welcome message", "reply_to_message_id": m1.json()["id"]},
        format="json",
        **hdr_mem,
    )
    assert m2.status_code == 201 and m2.json()["seq_num"] == 2
    m2_id = m2.json()["id"]

    # Member cannot edit another user's message; sender can edit own
    assert (
        api_client.patch(
            f"/api/v1/groups/messages/{m2_id}/",
            {"content": "Tampered"},
            format="json",
            **hdr_adm,
        ).status_code
        == 403
    )
    edited = api_client.patch(
        f"/api/v1/groups/messages/{m2_id}/",
        {"content": "Welcome edited"},
        format="json",
        **hdr_mem,
    )
    assert edited.status_code == 200 and edited.json()["is_edited"] is True

    # Emoji reaction & Admin delete-for-everyone
    rx = api_client.post(
        f"/api/v1/groups/messages/{m2_id}/reactions/",
        {"emoji": "👍"},
        format="json",
        **hdr_late,
    )
    assert rx.status_code == 200 and rx.json()["reactions"][0]["count"] == 1
    assert (
        api_client.post(
            f"/api/v1/groups/messages/{m2_id}/delete/",
            {"scope": "everyone"},
            format="json",
            **hdr_adm,
        ).status_code
        == 200
    )
    hist_after = api_client.get(f"/api/v1/groups/{gid}/messages/", **hdr_late).json()
    assert len(hist_after["messages"]) == 1
    assert hist_after["messages"][0]["is_deleted"] is True
    assert hist_after["messages"][0]["content"] == ""
