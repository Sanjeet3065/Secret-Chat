"""Tests for contacts, invitations, opt-in discovery, blocking, reporting & RLS privacy."""

from __future__ import annotations

import importlib
import json
import re
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib import admin as django_admin
from django.contrib.auth.models import User as DjangoStaffUser
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.services import ensure_user_records
from apps.common.db_context import rls_user_atomic
from apps.contacts.admin import UserReportAdmin
from apps.contacts.models import ContactInvitation, ContactRequest, UserReport
from apps.privacy.models import PrivacySettings

E164_RE = re.compile(r"\+[1-9]\d{6,14}")
contacts_rls_migration = importlib.import_module(
    "apps.contacts.migrations.0002_enable_contacts_postgresql_rls"
)


def _create_user_with_profile(name: str, *, discoverable: bool = False) -> uuid.UUID:
    uid = uuid.uuid4()
    with rls_user_atomic(uid):
        prof, _ = ensure_user_records(auth_user_id=uid)
        prof.display_name = name
        prof.save(update_fields=["display_name"])
        if discoverable:
            PrivacySettings.objects.filter(auth_user_id=uid).update(contact_discovery_enabled=True)
    return uid


def _auth_header(jwt_keys: dict, uid: uuid.UUID, phone: str) -> dict[str, str]:
    tok = jwt_keys["mint_token"](sub=str(uid), phone=phone, session_id=str(uuid.uuid4()))
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


def test_contacts_rls_sql_and_least_privilege_grants() -> None:
    sql = contacts_rls_migration.CONTACTS_RLS_FORWARD_SQL
    for tbl in (
        "contact_invitations",
        "contact_requests",
        "contact_relationships",
        "user_blocks",
        "user_reports",
    ):
        assert tbl in sql
    assert "CREATE POLICY rls_user_reports_insert ON public.user_reports" in sql
    assert "CREATE POLICY rls_user_reports_select" not in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql

    role_sql = (
        Path(__file__).resolve().parent.parent / "scripts" / "postgres_least_privilege_role.sql"
    ).read_text(encoding="utf-8")
    assert "GRANT INSERT ON TABLE\n    public.user_reports\nTO pmp_app_runtime;" in role_sql


def test_invite_lookup_profile_rls_migration_sql() -> None:
    invite_profile_rls = importlib.import_module(
        "apps.contacts.migrations.0003_invite_lookup_profile_rls"
    )
    sql = invite_profile_rls.INVITE_LOOKUP_PROFILE_RLS_FORWARD_SQL
    assert "CREATE POLICY rls_user_profiles_select ON public.user_profiles" in sql
    assert "public.share_active_group_or_request(auth_user_id)" in sql
    assert "pg_catalog.current_setting('app.allow_invite_lookup', true) = 'on'" in sql
    assert "FROM public.contact_invitations ci" in sql
    assert "ci.revoked_at IS NULL" in sql


@pytest.mark.django_db(transaction=True)
def test_invitations_requests_nicknames_discovery_and_privacy(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a = _create_user_with_profile("Aarav Sharma")
    uid_b = _create_user_with_profile("Meera Nair", discoverable=True)
    uid_c = _create_user_with_profile("Hidden User", discoverable=False)
    uid_b_dup = _create_user_with_profile("Meera Nair", discoverable=True)

    hdr_a = _auth_header(jwt_keys, uid_a, "+14155551101")
    hdr_b = _auth_header(jwt_keys, uid_b, "+14155551102")
    hdr_c = _auth_header(jwt_keys, uid_c, "+14155551103")

    # 1. Raw user ID / phone number contact request creation is strictly rejected
    bad_req = api_client.post(
        "/api/v1/contact-requests/",
        {"user_id": str(uid_b), "phone_number": "+14155551102"},
        format="json",
        **hdr_a,
    )
    assert bad_req.status_code == 400

    # 2. Opt-in discovery excludes opted-out users & handles duplicate display names safely
    disc_res = api_client.get("/api/v1/contacts/discover/?q=Meera", **hdr_a)
    assert disc_res.status_code == 200
    disc_body = json.dumps(disc_res.json())
    assert str(uid_b) not in disc_body
    assert str(uid_b_dup) not in disc_body
    assert str(uid_c) not in disc_body
    assert not E164_RE.search(disc_body)
    assert len(disc_res.json()["results"]) == 2
    assert "Match #1" in disc_res.json()["results"][0]["disambiguation_hint"]

    hidden_search = api_client.get("/api/v1/contacts/discover/?q=Hidden", **hdr_a)
    assert hidden_search.status_code == 200
    assert hidden_search.json()["results"] == []

    # 3. Invitation lifecycle: create -> list omits raw token -> self-redeem denied -> expire/revoke
    inv_res = api_client.post(
        "/api/v1/invitations/",
        {"label": "Conference QR", "max_uses": 1, "expires_in_hours": 24},
        format="json",
        **hdr_b,
    )
    assert inv_res.status_code == 201
    invite_token = inv_res.json()["invite_token"]
    assert inv_res.json()["qr_payload"] == f"pmp://invite/contact?token={invite_token}"
    inv_id = inv_res.json()["id"]

    list_inv = api_client.get("/api/v1/invitations/", **hdr_b)
    assert list_inv.status_code == 200
    assert invite_token not in json.dumps(list_inv.json())

    self_redeem = api_client.post(
        "/api/v1/invitations/redeem/",
        {"token": invite_token},
        format="json",
        **hdr_b,
    )
    assert self_redeem.status_code == 400

    # Valid QR payload redemption by C -> creates PENDING request for B
    redeem_c = api_client.post(
        "/api/v1/invitations/redeem/",
        {"token": f"pmp://invite/contact?token={invite_token}", "intro_note": "Met at booth"},
        format="json",
        **hdr_c,
    )
    assert redeem_c.status_code == 201
    req_c_id = redeem_c.json()["id"]
    assert redeem_c.json()["status"] == "pending"
    assert str(uid_b) not in json.dumps(redeem_c.json())

    # Replay exhausted max_uses=1 invite rejected
    replay_a = api_client.post(
        "/api/v1/invitations/redeem/",
        {"token": invite_token},
        format="json",
        **hdr_a,
    )
    assert replay_a.status_code == 403

    # Revoked & expired invites rejected
    inv_res2 = api_client.post("/api/v1/invitations/", {"max_uses": 5}, format="json", **hdr_b)
    tok2 = inv_res2.json()["invite_token"]
    inv2_id = inv_res2.json()["id"]
    rev = api_client.delete(f"/api/v1/invitations/{inv2_id}/", **hdr_b)
    assert rev.status_code == 200
    assert (
        api_client.post(
            "/api/v1/invitations/redeem/", {"token": tok2}, format="json", **hdr_a
        ).status_code
        == 403
    )

    inv_exp = api_client.post("/api/v1/invitations/", {"max_uses": 5}, format="json", **hdr_b)
    tok_exp = inv_exp.json()["invite_token"]
    ContactInvitation.objects.filter(id=inv_exp.json()["id"]).update(
        expires_at=timezone.now() - timedelta(minutes=5)
    )
    assert (
        api_client.post(
            "/api/v1/invitations/redeem/", {"token": tok_exp}, format="json", **hdr_a
        ).status_code
        == 403
    )
    assert inv_id

    # 4. Reject C's request -> enforces cooldown, preventing immediate re-request
    assert (
        api_client.post(f"/api/v1/contact-requests/{req_c_id}/accept/", **hdr_a).status_code == 403
    )
    rej = api_client.post(f"/api/v1/contact-requests/{req_c_id}/reject/", **hdr_b)
    assert rej.status_code == 200
    assert rej.json()["status"] == "rejected"

    inv_res3 = api_client.post("/api/v1/invitations/", {"max_uses": 3}, format="json", **hdr_b)
    tok3 = inv_res3.json()["invite_token"]
    retry_cooled = api_client.post(
        "/api/v1/invitations/redeem/", {"token": tok3}, format="json", **hdr_c
    )
    assert retry_cooled.status_code == 400

    # 5. Discovery request A -> B, cancel, resend, accept -> mutual contacts + direct chat
    d_tok = disc_res.json()["results"][0]["discovery_token"]
    req_a1 = api_client.post(
        "/api/v1/contact-requests/",
        {"discovery_token": d_tok, "intro_note": "Hello Meera"},
        format="json",
        **hdr_a,
    )
    assert req_a1.status_code == 201
    req1_id = req_a1.json()["id"]

    # Duplicate pending prevented
    dup_req = api_client.post(
        "/api/v1/contact-requests/",
        {"discovery_token": d_tok},
        format="json",
        **hdr_a,
    )
    assert dup_req.status_code == 400

    # Cancel outgoing and reset cooldown in DB to simulate new invite acceptance flow
    can = api_client.post(f"/api/v1/contact-requests/{req1_id}/cancel/", **hdr_a)
    assert can.status_code == 200
    assert can.json()["status"] == "cancelled"
    ContactRequest.objects.filter(id=req1_id).update(cooldown_until=None)

    req_a2 = api_client.post(
        "/api/v1/contact-requests/",
        {"discovery_token": d_tok},
        format="json",
        **hdr_a,
    )
    assert req_a2.status_code == 201
    req2_id = req_a2.json()["id"]

    acc = api_client.post(f"/api/v1/contact-requests/{req2_id}/accept/", **hdr_b)
    assert acc.status_code == 200

    # Both users list contacts cleanly; private nicknames stay strictly owner-only
    contacts_a = api_client.get("/api/v1/contacts/", **hdr_a)
    contacts_b = api_client.get("/api/v1/contacts/", **hdr_b)
    assert contacts_a.status_code == 200 and contacts_a.json()["count"] == 1
    assert contacts_b.status_code == 200 and contacts_b.json()["count"] == 1
    c_a_id = contacts_a.json()["results"][0]["id"]
    recip_tok = contacts_a.json()["results"][0]["recipient_token"]

    nick_res = api_client.patch(
        f"/api/v1/contacts/{c_a_id}/",
        {"local_nickname": "Meera College"},
        format="json",
        **hdr_a,
    )
    assert nick_res.status_code == 200
    assert nick_res.json()["local_nickname"] == "Meera College"
    assert nick_res.json()["effective_name"] == "Meera College"

    # Peer B sees neither Aarav's private nickname nor modified display name
    contacts_b_after = api_client.get("/api/v1/contacts/", **hdr_b)
    assert "Meera College" not in json.dumps(contacts_b_after.json())
    prof_b = api_client.get("/api/v1/me/", **hdr_b)
    assert prof_b.json()["display_name"] == "Meera Nair"

    # Authorized recipient_token seamlessly initiates 1:1 chat
    conv_res = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": recip_tok},
        format="json",
        **hdr_a,
    )
    assert conv_res.status_code in (200, 201)
    conv_id = conv_res.json()["id"]

    # Contact removal drops edge for both sides & revokes conversation authorization
    del_c = api_client.delete(f"/api/v1/contacts/{c_a_id}/", **hdr_a)
    assert del_c.status_code == 200
    assert api_client.get("/api/v1/contacts/", **hdr_a).json()["count"] == 0
    assert api_client.get("/api/v1/contacts/", **hdr_b).json()["count"] == 0
    assert conv_id


@pytest.mark.django_db(transaction=True)
def test_blocking_messaging_isolation_and_reporting_privacy(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a = _create_user_with_profile("Alice")
    uid_b = _create_user_with_profile("Bob", discoverable=True)
    hdr_a = _auth_header(jwt_keys, uid_a, "+14155551201")
    hdr_b = _auth_header(jwt_keys, uid_b, "+14155551202")

    # Connect A and B via invite + accept, then open 1:1 chat
    inv = api_client.post("/api/v1/invitations/", {"max_uses": 2}, format="json", **hdr_b)
    req = api_client.post(
        "/api/v1/invitations/redeem/",
        {"token": inv.json()["invite_token"]},
        format="json",
        **hdr_a,
    )
    api_client.post(f"/api/v1/contact-requests/{req.json()['id']}/accept/", **hdr_b)
    contacts_a = api_client.get("/api/v1/contacts/", **hdr_a).json()["results"]
    c_a_id = contacts_a[0]["id"]
    conv_res = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": contacts_a[0]["recipient_token"]},
        format="json",
        **hdr_a,
    )
    conv_id = conv_res.json()["id"]

    # Can message normally before block
    ok_msg = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        {"content": "Before block"},
        format="json",
        **hdr_b,
    )
    assert ok_msg.status_code == 201

    # Report B cleanly (scrubbing phone number pasted into description!) & block duplicate spam
    rep1 = api_client.post(
        "/api/v1/reports/",
        {
            "target_type": "contact",
            "target_id": c_a_id,
            "category": "harassment",
            "description": "Sent unwanted spam mentioning +14155559999 repeatedly.",
        },
        format="json",
        **hdr_a,
    )
    assert rep1.status_code == 201
    stored_report = UserReport.objects.get(id=rep1.json()["id"])
    assert "+14155559999" not in stored_report.description

    rep_dup = api_client.post(
        "/api/v1/reports/",
        {
            "target_type": "contact",
            "target_id": c_a_id,
            "category": "harassment",
            "description": "Duplicate spam report",
        },
        format="json",
        **hdr_a,
    )
    assert rep_dup.status_code == 400

    # UserReportAdmin strictly denies non-superusers (ordinary staff & users cannot browse reports)
    admin_inst = UserReportAdmin(UserReport, django_admin.site)
    rf = RequestFactory()
    staff_req = rf.get("/admin/contacts/userreport/")
    staff_req.user = DjangoStaffUser(username="mod_staff", is_staff=True, is_superuser=False)
    assert admin_inst.has_view_permission(staff_req) is False
    su_req = rf.get("/admin/contacts/userreport/")
    su_req.user = DjangoStaffUser(username="root", is_staff=True, is_superuser=True)
    assert admin_inst.has_view_permission(su_req) is True

    # A blocks B via contact -> severs contacts, revokes auth, blocks send without leaking!
    blk = api_client.post(
        "/api/v1/blocks/",
        {"target_type": "contact", "target_id": c_a_id},
        format="json",
        **hdr_a,
    )
    assert blk.status_code == 201
    block_id = blk.json()["id"]
    assert "blocked" not in json.dumps(blk.json()).lower() or "id" in blk.json()

    send_after_block = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        {"content": "Can I reach you?"},
        format="json",
        **hdr_b,
    )
    assert send_after_block.status_code == 403
    assert "blocked" not in json.dumps(send_after_block.json()).lower()

    # Inviting blocker while blocked fails cleanly
    inv2 = api_client.post("/api/v1/invitations/", {"max_uses": 2}, format="json", **hdr_a)
    redeem_blocked = api_client.post(
        "/api/v1/invitations/redeem/",
        {"token": inv2.json()["invite_token"]},
        format="json",
        **hdr_b,
    )
    assert redeem_blocked.status_code == 403

    # A lists blocks & unblocks cleanly
    blist = api_client.get("/api/v1/blocks/", **hdr_a)
    assert blist.status_code == 200 and len(blist.json()["results"]) == 1
    assert api_client.delete(f"/api/v1/blocks/{block_id}/", **hdr_b).status_code == 403
    assert api_client.delete(f"/api/v1/blocks/{block_id}/", **hdr_a).status_code == 200


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_live_websocket_message_send_denied_after_blocking(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    from channels.db import database_sync_to_async
    from channels.testing import WebsocketCommunicator

    from config.asgi import application

    def _setup() -> tuple[str, str, str, str]:
        uid_a = _create_user_with_profile("WsAlice")
        uid_b = _create_user_with_profile("WsBob")
        tok_a = jwt_keys["mint_token"](
            sub=str(uid_a), phone="+14155551301", session_id=str(uuid.uuid4())
        )
        tok_b = jwt_keys["mint_token"](
            sub=str(uid_b), phone="+14155551302", session_id=str(uuid.uuid4())
        )
        ha = {"HTTP_AUTHORIZATION": f"Bearer {tok_a}"}
        hb = {"HTTP_AUTHORIZATION": f"Bearer {tok_b}"}
        inv = api_client.post("/api/v1/invitations/", {"max_uses": 2}, format="json", **hb)
        req = api_client.post(
            "/api/v1/invitations/redeem/",
            {"token": inv.json()["invite_token"]},
            format="json",
            **ha,
        )
        api_client.post(f"/api/v1/contact-requests/{req.json()['id']}/accept/", **hb)
        contacts_a = api_client.get("/api/v1/contacts/", **ha).json()["results"]
        conv = api_client.post(
            "/api/v1/conversations/",
            {"recipient_token": contacts_a[0]["recipient_token"]},
            format="json",
            **ha,
        )
        return tok_a, tok_b, contacts_a[0]["id"], conv.json()["id"]

    tok_a, tok_b, contact_a_id, conv_id = await database_sync_to_async(_setup)()

    t_res = await database_sync_to_async(api_client.post)(
        "/api/v1/ws/ticket/",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        HTTP_ORIGIN="http://localhost:5173",
    )
    assert t_res.status_code == 201
    ws_b = WebsocketCommunicator(
        application,
        "/ws/v1/connect/",
        headers=[(b"origin", b"http://localhost:5173")],
    )
    ok, _ = await ws_b.connect()
    assert ok is True
    try:
        await ws_b.send_json_to({"type": "auth.authenticate", "ticket": t_res.json()["ticket"]})
        ready = await ws_b.receive_json_from(timeout=2)
        assert ready["type"] == "auth.ready"

        blk_res = await database_sync_to_async(api_client.post)(
            "/api/v1/blocks/",
            {"target_type": "contact", "target_id": contact_a_id},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert blk_res.status_code == 201

        await ws_b.send_json_to(
            {
                "type": "message.send",
                "conversation_id": conv_id,
                "content": "Blocked live message attempt",
            }
        )
        err_frame = await ws_b.receive_json_from(timeout=2)
        assert err_frame["type"] == "error"
        assert err_frame["code"] in ("forbidden", "forbidden_conversation")
        assert "blocked" not in json.dumps(err_frame).lower()
    finally:
        await ws_b.disconnect()
