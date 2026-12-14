"""Phase 06 contacts, consent invitations, blocking, and reporting services."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.accounts.services import record_audit_event
from apps.common.capability_tokens import sign_capability_token, verify_capability_token
from apps.common.db_context import rls_elevated_scope
from apps.common.logging import scrub_sensitive_text
from apps.contacts.models import (
    ContactInvitation,
    ContactRelationship,
    ContactRequest,
    UserBlock,
    UserReport,
)
from apps.privacy.models import PrivacySettings
from apps.profiles.models import UserProfile

_CONTACT_DISCOVERY_PURPOSE = "contact_discovery"
_CONTACT_DISCOVERY_DOMAIN = "pmp-phase06-contact-discovery"
_CONTACT_INVITE_URI_PREFIX = "pmp://invite/contact?token="


def hash_invitation_token(raw_token: str) -> bytes:
    """Hash invitation token via SHA-256 so plaintext secrets are never stored in DB."""
    return hashlib.sha256(raw_token.encode("utf-8")).digest()


def extract_token_from_input(raw_value: str) -> str:
    """Accept either raw high-entropy token or `pmp://invite/...?...token=...` QR payload."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        raise ValidationError("Invitation token is required.")
    if cleaned.startswith("pmp://") or cleaned.startswith("https://") or "token=" in cleaned:
        parsed = urlparse(cleaned)
        qs = parse_qs(parsed.query)
        token_list = qs.get("token") or []
        if token_list and token_list[0].strip():
            return token_list[0].strip()
    return cleaned


def is_blocked_pair(user_a: uuid.UUID, user_b: uuid.UUID) -> bool:
    """Return True if either account has blocked the other."""
    if user_a == user_b:
        return False
    with rls_elevated_scope("app.allow_block_check"):
        return UserBlock.objects.filter(
            Q(blocker_auth_user_id=user_a, blocked_auth_user_id=user_b)
            | Q(blocker_auth_user_id=user_b, blocked_auth_user_id=user_a)
        ).exists()


def get_blocked_peer_ids(auth_user_id: uuid.UUID) -> set[uuid.UUID]:
    """Return set of peer IDs having a block relationship in either direction."""
    with rls_elevated_scope("app.allow_block_check"):
        rows = UserBlock.objects.filter(
            Q(blocker_auth_user_id=auth_user_id) | Q(blocked_auth_user_id=auth_user_id)
        ).values_list("blocker_auth_user_id", "blocked_auth_user_id")
        blocked: set[uuid.UUID] = set()
        for blocker_id, blocked_id in rows:
            blocked.add(blocked_id if blocker_id == auth_user_id else blocker_id)
        return blocked


def are_mutual_contacts(user_a: uuid.UUID, user_b: uuid.UUID) -> bool:
    """Check whether active contact relationship exists cleanly."""
    return ContactRelationship.objects.filter(
        owner_auth_user_id=user_a,
        contact_auth_user_id=user_b,
    ).exists()


def _normalize_intro_note(raw_note: str | None) -> str:
    cleaned = " ".join((raw_note or "").strip().split())
    if len(cleaned) > 160:
        raise ValidationError("Introduction note must be 160 characters or fewer.")
    return cleaned


def _validate_nickname(raw_nickname: str | None) -> str:
    if raw_nickname is None:
        return ""
    cleaned = " ".join(raw_nickname.strip().split())
    if len(cleaned) > 64:
        raise ValidationError("Local nickname must be 64 characters or fewer.")
    return cleaned


def _check_active_profiles(
    first_id: uuid.UUID, second_id: uuid.UUID
) -> dict[uuid.UUID, UserProfile]:
    profiles = {
        p.auth_user_id: p
        for p in UserProfile.objects.filter(auth_user_id__in=[first_id, second_id])
    }
    p1 = profiles.get(first_id)
    p2 = profiles.get(second_id)
    if (
        p1 is None
        or p2 is None
        or p1.account_status != UserProfile.AccountStatus.ACTIVE
        or p2.account_status != UserProfile.AccountStatus.ACTIVE
    ):
        raise PermissionDenied("Contact action is unavailable for this account.")
    return profiles


def _create_pending_request(
    *,
    requester_auth_user_id: uuid.UUID,
    recipient_auth_user_id: uuid.UUID,
    source: str,
    intro_note: str = "",
) -> ContactRequest:
    if requester_auth_user_id == recipient_auth_user_id:
        raise ValidationError("You cannot send a contact request to yourself.")

    if is_blocked_pair(requester_auth_user_id, recipient_auth_user_id):
        raise PermissionDenied("Contact request cannot be completed.")

    profiles = _check_active_profiles(requester_auth_user_id, recipient_auth_user_id)

    if are_mutual_contacts(requester_auth_user_id, recipient_auth_user_id):
        raise ValidationError("This person is already in your contacts.")

    now = timezone.now()
    max_pending = int(getattr(settings, "CONTACT_MAX_PENDING_REQUESTS", 25))
    pending_count = ContactRequest.objects.filter(
        requester_auth_user_id=requester_auth_user_id,
        status=ContactRequest.Status.PENDING,
    ).count()
    if pending_count >= max_pending:
        raise ValidationError(f"Pending outgoing contact request limit ({max_pending}) reached.")

    existing_same = ContactRequest.objects.filter(
        requester_auth_user_id=requester_auth_user_id,
        recipient_auth_user_id=recipient_auth_user_id,
        status=ContactRequest.Status.PENDING,
    ).first()
    if existing_same is not None:
        raise ValidationError("A pending contact request already exists for this recipient.")

    existing_reverse = ContactRequest.objects.filter(
        requester_auth_user_id=recipient_auth_user_id,
        recipient_auth_user_id=requester_auth_user_id,
        status=ContactRequest.Status.PENDING,
    ).first()
    if existing_reverse is not None:
        raise ValidationError(
            "You already have a pending incoming request from this user. Review pending requests."
        )

    cooldown_active = ContactRequest.objects.filter(
        requester_auth_user_id=requester_auth_user_id,
        recipient_auth_user_id=recipient_auth_user_id,
        status__in=[ContactRequest.Status.REJECTED, ContactRequest.Status.CANCELLED],
        cooldown_until__gt=now,
    ).exists()
    if cooldown_active:
        raise ValidationError("Cannot send another request so soon after an earlier decline.")

    clean_note = _normalize_intro_note(intro_note)
    try:
        with transaction.atomic():
            req = ContactRequest.objects.create(
                requester_auth_user_id=requester_auth_user_id,
                recipient_auth_user_id=recipient_auth_user_id,
                status=ContactRequest.Status.PENDING,
                source=source,
                intro_note=clean_note,
            )
    except IntegrityError as exc:
        raise ValidationError(
            "A pending contact request already exists for this recipient."
        ) from exc

    record_audit_event(
        actor_auth_user_id=requester_auth_user_id,
        event_type="contact.request_sent",
        event_reference=str(req.id)[:16],
    )
    req._cached_peer_name = profiles[recipient_auth_user_id].display_name  # type: ignore[attr-defined]
    return req


def serialize_invitation_dto(
    inv: ContactInvitation,
    *,
    plaintext_token: str | None = None,
) -> dict[str, Any]:
    now = timezone.now()
    is_exhausted = inv.max_uses is not None and inv.use_count >= inv.max_uses
    is_active = inv.revoked_at is None and inv.expires_at > now and not is_exhausted
    remaining = None if inv.max_uses is None else max(0, inv.max_uses - inv.use_count)
    dto: dict[str, Any] = {
        "id": str(inv.id),
        "label": inv.label,
        "max_uses": inv.max_uses,
        "use_count": inv.use_count,
        "remaining_uses": remaining,
        "expires_at": inv.expires_at.isoformat(),
        "revoked_at": inv.revoked_at.isoformat() if inv.revoked_at else None,
        "is_active": is_active,
        "created_at": inv.created_at.isoformat(),
    }
    if plaintext_token is not None:
        dto["invite_token"] = plaintext_token
        dto["qr_payload"] = f"{_CONTACT_INVITE_URI_PREFIX}{plaintext_token}"
    return dto


def create_contact_invitation(
    *,
    creator_auth_user_id: uuid.UUID,
    label: str = "",
    max_uses: int | None = 1,
    expires_in_hours: int | None = None,
) -> dict[str, Any]:
    """Create a revocable, hashed, high-entropy contact invite token & QR payload."""
    default_hours = int(getattr(settings, "CONTACT_INVITE_DEFAULT_TTL_HOURS", 72))
    hours = default_hours if expires_in_hours is None else int(expires_in_hours)
    if hours < 1 or hours > 24 * 30:
        raise ValidationError("Invitation expiry must be between 1 and 720 hours.")

    uses_ceiling = int(getattr(settings, "CONTACT_INVITE_MAX_USES", 100))
    if max_uses is not None and (max_uses < 1 or max_uses > uses_ceiling):
        raise ValidationError(f"max_uses must be between 1 and {uses_ceiling}.")

    active_count = ContactInvitation.objects.filter(
        creator_auth_user_id=creator_auth_user_id,
        revoked_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).count()
    if active_count >= 25:
        raise ValidationError("Active personal invitations limit (25) reached.")

    clean_label = " ".join((label or "").strip().split())[:64]
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_invitation_token(raw_token)
    expires_at = timezone.now() + timedelta(hours=hours)

    inv = ContactInvitation.objects.create(
        creator_auth_user_id=creator_auth_user_id,
        token_hash=token_hash,
        label=clean_label,
        max_uses=max_uses,
        expires_at=expires_at,
    )
    record_audit_event(
        actor_auth_user_id=creator_auth_user_id,
        event_type="contact.invite_created",
        event_reference=str(inv.id)[:16],
    )
    return serialize_invitation_dto(inv, plaintext_token=raw_token)


def list_contact_invitations(*, creator_auth_user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = ContactInvitation.objects.filter(creator_auth_user_id=creator_auth_user_id).order_by(
        "-created_at"
    )[:50]
    return [serialize_invitation_dto(row) for row in rows]


def revoke_contact_invitation(
    *,
    creator_auth_user_id: uuid.UUID,
    invitation_id: uuid.UUID,
) -> dict[str, Any]:
    inv = ContactInvitation.objects.filter(
        id=invitation_id,
        creator_auth_user_id=creator_auth_user_id,
    ).first()
    if inv is None:
        raise PermissionDenied("Invitation not found or access denied.")
    if inv.revoked_at is None:
        inv.revoked_at = timezone.now()
        inv.save(update_fields=["revoked_at", "updated_at"])
        record_audit_event(
            actor_auth_user_id=creator_auth_user_id,
            event_type="contact.invite_revoked",
            event_reference=str(inv.id)[:16],
        )
    return serialize_invitation_dto(inv)


def redeem_contact_invitation(
    *,
    redeemer_auth_user_id: uuid.UUID,
    raw_token: str,
    intro_note: str = "",
) -> dict[str, Any]:
    """Validate and atomically redeem a revocable invitation into a PENDING ContactRequest."""
    token = extract_token_from_input(raw_token)
    token_hash = hash_invitation_token(token)
    now = timezone.now()

    with rls_elevated_scope("app.allow_invite_lookup", "app.allow_block_check"):
        with transaction.atomic():
            inv = (
                ContactInvitation.objects.select_for_update().filter(token_hash=token_hash).first()
            )
            if inv is None:
                raise PermissionDenied("Invalid or unrecognized invitation token.")
            if inv.revoked_at is not None:
                raise PermissionDenied("This invitation has been revoked.")
            if inv.expires_at <= now:
                raise PermissionDenied("This invitation has expired.")
            if inv.max_uses is not None and inv.use_count >= inv.max_uses:
                raise PermissionDenied("This invitation has reached its maximum uses.")
            if inv.creator_auth_user_id == redeemer_auth_user_id:
                raise ValidationError("You cannot redeem your own personal invitation.")

            req = _create_pending_request(
                requester_auth_user_id=redeemer_auth_user_id,
                recipient_auth_user_id=inv.creator_auth_user_id,
                source=ContactRequest.Source.INVITE_LINK,
                intro_note=intro_note,
            )
            ContactInvitation.objects.filter(id=inv.id).update(
                use_count=F("use_count") + 1,
                updated_at=now,
            )

    return serialize_contact_request_dto(
        req,
        viewer_auth_user_id=redeemer_auth_user_id,
        peer_display_name=getattr(req, "_cached_peer_name", "Member"),
    )


def discover_opted_in_users(
    *,
    actor_auth_user_id: uuid.UUID,
    query: str,
) -> list[dict[str, Any]]:
    """
    Opt-in, consent-bounded display-name lookup (`allow_search_by_name = True` ONLY).
    Never exposes global directory pagination, phones, `@handles`, or raw auth_user_id.
    """
    clean_q = " ".join((query or "").strip().split())
    if len(clean_q) < 3:
        raise ValidationError("Enter at least 3 characters to search opt-in display names.")
    if len(clean_q) > 64:
        raise ValidationError("Search query must be 64 characters or fewer.")

    blocked_ids = get_blocked_peer_ids(actor_auth_user_id)
    existing_contact_ids = set(
        ContactRelationship.objects.filter(owner_auth_user_id=actor_auth_user_id).values_list(
            "contact_auth_user_id", flat=True
        )
    )
    excluded = {actor_auth_user_id, *blocked_ids, *existing_contact_ids}

    with rls_elevated_scope("app.allow_discovery_search", "app.allow_privacy_eval"):
        opted_in_ids = list(
            PrivacySettings.objects.filter(contact_discovery_enabled=True)
            .exclude(auth_user_id__in=excluded)
            .values_list("auth_user_id", flat=True)
        )
        if not opted_in_ids:
            return []
        matches = list(
            UserProfile.objects.filter(
                auth_user_id__in=opted_in_ids,
                account_status=UserProfile.AccountStatus.ACTIVE,
                display_name__icontains=clean_q,
            ).order_by("display_name", "created_at")[:10]
        )

    # Disambiguate duplicate display names solely with non-PII ordinal labels when duplicated.
    name_counts: dict[str, int] = {}
    for p in matches:
        lowered = p.display_name.lower()
        name_counts[lowered] = name_counts.get(lowered, 0) + 1

    seen_index: dict[str, int] = {}
    results: list[dict[str, Any]] = []
    for p in matches:
        lowered = p.display_name.lower()
        seen_index[lowered] = seen_index.get(lowered, 0) + 1
        hint = (
            f"Match #{seen_index[lowered]} (opt-in account)"
            if name_counts[lowered] > 1
            else "Opt-in account"
        )
        token = sign_capability_token(
            purpose=_CONTACT_DISCOVERY_PURPOSE,
            actor_auth_user_id=actor_auth_user_id,
            target_auth_user_id=p.auth_user_id,
            ttl_seconds=900,
            domain_label=_CONTACT_DISCOVERY_DOMAIN,
        )
        results.append(
            {
                "discovery_token": token,
                "display_name": p.display_name,
                "disambiguation_hint": hint,
            }
        )
    return results


def create_contact_request_by_token(
    *,
    requester_auth_user_id: uuid.UUID,
    discovery_token: str | None = None,
    invite_token: str | None = None,
    intro_note: str = "",
) -> dict[str, Any]:
    if invite_token:
        return redeem_contact_invitation(
            redeemer_auth_user_id=requester_auth_user_id,
            raw_token=invite_token,
            intro_note=intro_note,
        )
    if not discovery_token:
        raise ValidationError("A valid invite_token or discovery_token is required.")

    target_id = verify_capability_token(
        token=discovery_token,
        expected_purpose=_CONTACT_DISCOVERY_PURPOSE,
        actor_auth_user_id=requester_auth_user_id,
        domain_label=_CONTACT_DISCOVERY_DOMAIN,
    )
    with rls_elevated_scope("app.allow_privacy_eval", "app.allow_block_check"):
        target_privacy = PrivacySettings.objects.filter(auth_user_id=target_id).first()
        if target_privacy is None or not target_privacy.contact_discovery_enabled:
            raise PermissionDenied("Recipient does not allow discovery requests.")

    with rls_elevated_scope("app.allow_discovery_search", "app.allow_block_check"):
        req = _create_pending_request(
            requester_auth_user_id=requester_auth_user_id,
            recipient_auth_user_id=target_id,
            source=ContactRequest.Source.DISCOVERY,
            intro_note=intro_note,
        )
    return serialize_contact_request_dto(
        req,
        viewer_auth_user_id=requester_auth_user_id,
        peer_display_name=getattr(req, "_cached_peer_name", "Member"),
    )


def serialize_contact_request_dto(
    req: ContactRequest,
    *,
    viewer_auth_user_id: uuid.UUID,
    peer_display_name: str,
) -> dict[str, Any]:
    direction = "outgoing" if req.requester_auth_user_id == viewer_auth_user_id else "incoming"
    return {
        "id": str(req.id),
        "direction": direction,
        "peer_display_name": peer_display_name,
        "status": req.status,
        "source": req.source,
        "intro_note": req.intro_note,
        "created_at": req.created_at.isoformat(),
        "responded_at": req.responded_at.isoformat() if req.responded_at else None,
    }


def list_contact_requests(
    *,
    user_auth_user_id: uuid.UUID,
    direction: str = "all",
    status_filter: str = "pending",
) -> list[dict[str, Any]]:
    qs = ContactRequest.objects.filter(
        Q(requester_auth_user_id=user_auth_user_id) | Q(recipient_auth_user_id=user_auth_user_id)
    )
    if direction == "incoming":
        qs = qs.filter(recipient_auth_user_id=user_auth_user_id)
    elif direction == "outgoing":
        qs = qs.filter(requester_auth_user_id=user_auth_user_id)
    if status_filter != "all":
        qs = qs.filter(status=status_filter)

    rows = list(qs.order_by("-created_at")[:100])
    peer_ids = [
        r.recipient_auth_user_id
        if r.requester_auth_user_id == user_auth_user_id
        else r.requester_auth_user_id
        for r in rows
    ]
    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=peer_ids)
    }
    return [
        serialize_contact_request_dto(
            r,
            viewer_auth_user_id=user_auth_user_id,
            peer_display_name=names.get(
                r.recipient_auth_user_id
                if r.requester_auth_user_id == user_auth_user_id
                else r.requester_auth_user_id,
                "Member",
            ),
        )
        for r in rows
    ]


def accept_contact_request(
    *,
    actor_auth_user_id: uuid.UUID,
    request_id: uuid.UUID,
) -> dict[str, Any]:
    from apps.messaging.services import authorize_direct_conversation

    with rls_elevated_scope("app.allow_contact_sync", "app.allow_block_check"):
        with transaction.atomic():
            req = ContactRequest.objects.select_for_update().filter(id=request_id).first()
            if req is None or req.recipient_auth_user_id != actor_auth_user_id:
                raise PermissionDenied("Contact request not found or access denied.")
            if req.status != ContactRequest.Status.PENDING:
                raise ValidationError("Only pending requests can be accepted.")
            if is_blocked_pair(req.requester_auth_user_id, req.recipient_auth_user_id):
                raise PermissionDenied("Contact request cannot be completed.")

            profiles = _check_active_profiles(
                req.requester_auth_user_id, req.recipient_auth_user_id
            )
            now = timezone.now()
            req.status = ContactRequest.Status.ACCEPTED
            req.responded_at = now
            req.cooldown_until = None
            req.save(update_fields=["status", "responded_at", "cooldown_until", "updated_at"])

            # Clear any opposite pending duplicate cleanly
            ContactRequest.objects.filter(
                requester_auth_user_id=req.recipient_auth_user_id,
                recipient_auth_user_id=req.requester_auth_user_id,
                status=ContactRequest.Status.PENDING,
            ).update(status=ContactRequest.Status.CANCELLED, responded_at=now, updated_at=now)

            rel_source = (
                ContactRelationship.Source.INVITE_LINK
                if req.source == ContactRequest.Source.INVITE_LINK
                else ContactRelationship.Source.DISCOVERY
            )
            owner_edge, _ = ContactRelationship.objects.get_or_create(
                owner_auth_user_id=actor_auth_user_id,
                contact_auth_user_id=req.requester_auth_user_id,
                defaults={"source": rel_source},
            )
            ContactRelationship.objects.get_or_create(
                owner_auth_user_id=req.requester_auth_user_id,
                contact_auth_user_id=actor_auth_user_id,
                defaults={"source": rel_source},
            )
            authorize_direct_conversation(
                user_a=actor_auth_user_id,
                user_b=req.requester_auth_user_id,
                granted_by=actor_auth_user_id,
                source="contact_accept",
            )

    record_audit_event(
        actor_auth_user_id=actor_auth_user_id,
        event_type="contact.request_accepted",
        event_reference=str(req.id)[:16],
    )
    return serialize_contact_dto(
        owner_edge,
        display_name=profiles[req.requester_auth_user_id].display_name,
    )


def reject_contact_request(
    *,
    actor_auth_user_id: uuid.UUID,
    request_id: uuid.UUID,
) -> dict[str, Any]:
    cooldown_days = int(getattr(settings, "CONTACT_REJECTION_COOLDOWN_DAYS", 30))
    now = timezone.now()
    with transaction.atomic():
        req = ContactRequest.objects.select_for_update().filter(id=request_id).first()
        if req is None or req.recipient_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Contact request not found or access denied.")
        if req.status != ContactRequest.Status.PENDING:
            raise ValidationError("Only pending requests can be rejected.")
        req.status = ContactRequest.Status.REJECTED
        req.responded_at = now
        req.cooldown_until = now + timedelta(days=cooldown_days)
        req.save(update_fields=["status", "responded_at", "cooldown_until", "updated_at"])

    peer_prof = UserProfile.objects.filter(auth_user_id=req.requester_auth_user_id).first()
    record_audit_event(
        actor_auth_user_id=actor_auth_user_id,
        event_type="contact.request_rejected",
        event_reference=str(req.id)[:16],
    )
    return serialize_contact_request_dto(
        req,
        viewer_auth_user_id=actor_auth_user_id,
        peer_display_name=peer_prof.display_name if peer_prof else "Member",
    )


def cancel_contact_request(
    *,
    actor_auth_user_id: uuid.UUID,
    request_id: uuid.UUID,
) -> dict[str, Any]:
    now = timezone.now()
    with transaction.atomic():
        req = ContactRequest.objects.select_for_update().filter(id=request_id).first()
        if req is None or req.requester_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Contact request not found or access denied.")
        if req.status != ContactRequest.Status.PENDING:
            raise ValidationError("Only pending requests can be cancelled.")
        req.status = ContactRequest.Status.CANCELLED
        req.responded_at = now
        req.save(update_fields=["status", "responded_at", "updated_at"])

    peer_prof = UserProfile.objects.filter(auth_user_id=req.recipient_auth_user_id).first()
    record_audit_event(
        actor_auth_user_id=actor_auth_user_id,
        event_type="contact.request_cancelled",
        event_reference=str(req.id)[:16],
    )
    return serialize_contact_request_dto(
        req,
        viewer_auth_user_id=actor_auth_user_id,
        peer_display_name=peer_prof.display_name if peer_prof else "Member",
    )


def serialize_contact_dto(
    edge: ContactRelationship,
    *,
    display_name: str,
) -> dict[str, Any]:
    from apps.messaging.services import issue_recipient_authorization_token

    token = issue_recipient_authorization_token(
        actor_auth_user_id=edge.owner_auth_user_id,
        recipient_auth_user_id=edge.contact_auth_user_id,
    )
    effective = edge.local_nickname or display_name
    return {
        "id": str(edge.id),
        "display_name": display_name,
        "local_nickname": edge.local_nickname,
        "effective_name": effective,
        "source": edge.source,
        "recipient_token": token,
        "created_at": edge.created_at.isoformat(),
        "updated_at": edge.updated_at.isoformat(),
    }


def list_contacts_for_user(
    *,
    owner_auth_user_id: uuid.UUID,
    search_query: str = "",
) -> list[dict[str, Any]]:
    blocked = get_blocked_peer_ids(owner_auth_user_id)
    edges = list(
        ContactRelationship.objects.filter(owner_auth_user_id=owner_auth_user_id).order_by(
            "created_at"
        )
    )
    edges = [e for e in edges if e.contact_auth_user_id not in blocked]
    if not edges:
        return []

    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[e.contact_auth_user_id for e in edges],
            account_status=UserProfile.AccountStatus.ACTIVE,
        )
    }
    trimmed_q = search_query.strip().lower()
    results: list[dict[str, Any]] = []
    for edge in edges:
        display_name = names.get(edge.contact_auth_user_id)
        if display_name is None:
            continue
        if trimmed_q and (
            trimmed_q not in display_name.lower() and trimmed_q not in edge.local_nickname.lower()
        ):
            continue
        results.append(serialize_contact_dto(edge, display_name=display_name))
    results.sort(key=lambda item: item["effective_name"].lower())
    return results


def update_contact_nickname(
    *,
    owner_auth_user_id: uuid.UUID,
    contact_id: uuid.UUID,
    local_nickname: str | None,
) -> dict[str, Any]:
    edge = ContactRelationship.objects.filter(
        id=contact_id,
        owner_auth_user_id=owner_auth_user_id,
    ).first()
    if edge is None:
        raise PermissionDenied("Contact not found or access denied.")

    clean_nickname = _validate_nickname(local_nickname)
    edge.local_nickname = clean_nickname
    edge.save(update_fields=["local_nickname", "updated_at"])
    prof = UserProfile.objects.filter(auth_user_id=edge.contact_auth_user_id).first()
    return serialize_contact_dto(edge, display_name=prof.display_name if prof else "Member")


def remove_contact(
    *,
    owner_auth_user_id: uuid.UUID,
    contact_id: uuid.UUID,
) -> dict[str, Any]:
    from apps.messaging.models import DirectConversationAuthorization, canonical_uuid_pair

    with rls_elevated_scope("app.allow_contact_sync"):
        with transaction.atomic():
            edge = ContactRelationship.objects.filter(
                id=contact_id,
                owner_auth_user_id=owner_auth_user_id,
            ).first()
            if edge is None:
                raise PermissionDenied("Contact not found or access denied.")
            peer_id = edge.contact_auth_user_id
            ContactRelationship.objects.filter(
                Q(owner_auth_user_id=owner_auth_user_id, contact_auth_user_id=peer_id)
                | Q(owner_auth_user_id=peer_id, contact_auth_user_id=owner_auth_user_id)
            ).delete()
            low_id, high_id = canonical_uuid_pair(owner_auth_user_id, peer_id)
            DirectConversationAuthorization.objects.filter(
                user_low_auth_id=low_id,
                user_high_auth_id=high_id,
                revoked_at__isnull=True,
            ).update(revoked_at=timezone.now(), updated_at=timezone.now())

    record_audit_event(
        actor_auth_user_id=owner_auth_user_id,
        event_type="contact.removed",
        event_reference=str(contact_id)[:16],
    )
    return {"removed": True, "contact_id": str(contact_id)}


def _resolve_target_auth_id(
    *,
    actor_auth_user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    group_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Resolve peer auth_user_id strictly from caller-accessible server records."""
    if target_type == "contact":
        edge = ContactRelationship.objects.filter(
            id=target_id,
            owner_auth_user_id=actor_auth_user_id,
        ).first()
        if edge is None:
            raise PermissionDenied("Target contact not found or access denied.")
        return edge.contact_auth_user_id

    if target_type == "contact_request":
        req = (
            ContactRequest.objects.filter(id=target_id)
            .filter(
                Q(requester_auth_user_id=actor_auth_user_id)
                | Q(recipient_auth_user_id=actor_auth_user_id)
            )
            .first()
        )
        if req is None:
            raise PermissionDenied("Target contact request not found or access denied.")
        return (
            req.requester_auth_user_id
            if req.recipient_auth_user_id == actor_auth_user_id
            else req.recipient_auth_user_id
        )

    if target_type == "direct_conversation":
        from apps.messaging.models import DirectConversation

        conv = (
            DirectConversation.objects.filter(id=target_id)
            .filter(
                Q(participant_low_auth_id=actor_auth_user_id)
                | Q(participant_high_auth_id=actor_auth_user_id)
            )
            .first()
        )
        if conv is None:
            raise PermissionDenied("Target conversation not found or access denied.")
        return (
            conv.participant_high_auth_id
            if conv.participant_low_auth_id == actor_auth_user_id
            else conv.participant_low_auth_id
        )

    if target_type == "group_participant":
        from apps.groups.models import GroupParticipant

        caller_gp = GroupParticipant.objects.filter(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
        ).first()
        if caller_gp is None:
            raise PermissionDenied("Group membership required for this operation.")
        target_gp = GroupParticipant.objects.filter(
            id=target_id,
            group_id=group_id,
            status=GroupParticipant.Status.ACTIVE,
        ).first()
        if target_gp is None:
            raise PermissionDenied("Target group member not found.")
        return target_gp.user_auth_user_id

    raise ValidationError("Unsupported target reference type.")


def block_user(
    *,
    blocker_auth_user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    group_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Create a persistent block and sever contacts, pending requests & direct authorizations."""
    from apps.calls.services import terminate_calls_for_blocked_pair
    from apps.messaging.models import DirectConversationAuthorization, canonical_uuid_pair
    from apps.messaging.realtime import dispatch_group_event_sync, user_group_name

    target_auth_id = _resolve_target_auth_id(
        actor_auth_user_id=blocker_auth_user_id,
        target_type=target_type,
        target_id=target_id,
        group_id=group_id,
    )
    if target_auth_id == blocker_auth_user_id:
        raise ValidationError("You cannot block yourself.")

    now = timezone.now()
    call_ws_events: list[dict[str, Any]] = []
    with rls_elevated_scope(
        "app.allow_contact_sync", "app.allow_block_check", "app.allow_call_cleanup"
    ):
        with transaction.atomic():
            block, _ = UserBlock.objects.get_or_create(
                blocker_auth_user_id=blocker_auth_user_id,
                blocked_auth_user_id=target_auth_id,
            )
            ContactRequest.objects.filter(
                Q(
                    requester_auth_user_id=blocker_auth_user_id,
                    recipient_auth_user_id=target_auth_id,
                )
                | Q(
                    requester_auth_user_id=target_auth_id,
                    recipient_auth_user_id=blocker_auth_user_id,
                ),
                status=ContactRequest.Status.PENDING,
            ).update(
                status=ContactRequest.Status.CANCELLED,
                responded_at=now,
                updated_at=now,
            )
            ContactRelationship.objects.filter(
                Q(owner_auth_user_id=blocker_auth_user_id, contact_auth_user_id=target_auth_id)
                | Q(owner_auth_user_id=target_auth_id, contact_auth_user_id=blocker_auth_user_id)
            ).delete()
            low_id, high_id = canonical_uuid_pair(blocker_auth_user_id, target_auth_id)
            DirectConversationAuthorization.objects.filter(
                user_low_auth_id=low_id,
                user_high_auth_id=high_id,
                revoked_at__isnull=True,
            ).update(revoked_at=now, updated_at=now)
            call_ws_events = terminate_calls_for_blocked_pair(
                blocker_auth_user_id=blocker_auth_user_id,
                target_auth_user_id=target_auth_id,
            )

    for ev in call_ws_events:
        target_uid = ev.get("target_auth_user_id")
        payload = ev.get("payload")
        if target_uid and isinstance(payload, dict):
            dispatch_group_event_sync(user_group_name(target_uid), payload)

    prof = UserProfile.objects.filter(auth_user_id=target_auth_id).first()
    record_audit_event(
        actor_auth_user_id=blocker_auth_user_id,
        event_type="safety.user_blocked",
        event_reference=str(block.id)[:16],
    )
    return {
        "id": str(block.id),
        "display_name": prof.display_name if prof else "Member",
        "created_at": block.created_at.isoformat(),
    }


def list_blocked_users(*, blocker_auth_user_id: uuid.UUID) -> list[dict[str, Any]]:
    blocks = list(UserBlock.objects.filter(blocker_auth_user_id=blocker_auth_user_id))
    if not blocks:
        return []
    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[b.blocked_auth_user_id for b in blocks]
        )
    }
    return [
        {
            "id": str(b.id),
            "display_name": names.get(b.blocked_auth_user_id, "Member"),
            "created_at": b.created_at.isoformat(),
        }
        for b in blocks
    ]


def unblock_user(
    *,
    blocker_auth_user_id: uuid.UUID,
    block_id: uuid.UUID,
) -> dict[str, Any]:
    block = UserBlock.objects.filter(
        id=block_id,
        blocker_auth_user_id=blocker_auth_user_id,
    ).first()
    if block is None:
        raise PermissionDenied("Block entry not found or access denied.")
    block.delete()
    record_audit_event(
        actor_auth_user_id=blocker_auth_user_id,
        event_type="safety.user_unblocked",
        event_reference=str(block_id)[:16],
    )
    return {"unblocked": True, "id": str(block_id)}


def submit_user_report(
    *,
    reporter_auth_user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    category: str,
    description: str,
    group_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    clean_cat = (category or "").strip().lower()
    allowed_categories = {choice for choice, _ in UserReport.Category.choices}
    if clean_cat not in allowed_categories:
        raise ValidationError("Invalid report category.")

    raw_clean = " ".join((description or "").strip().split())
    if not raw_clean:
        raise ValidationError("Report description is required.")
    if len(raw_clean) > 500:
        raise ValidationError("Report description must be 500 characters or fewer.")
    clean_desc = scrub_sensitive_text(raw_clean)[:500]

    target_auth_id = _resolve_target_auth_id(
        actor_auth_user_id=reporter_auth_user_id,
        target_type=target_type,
        target_id=target_id,
        group_id=group_id,
    )
    if target_auth_id == reporter_auth_user_id:
        raise ValidationError("You cannot report your own account.")

    cutoff = timezone.now() - timedelta(hours=24)
    recent_dup = UserReport.objects.filter(
        reporter_auth_user_id=reporter_auth_user_id,
        reported_auth_user_id=target_auth_id,
        category=clean_cat,
        created_at__gte=cutoff,
    ).exists()
    if recent_dup:
        raise ValidationError("A similar report for this account was already submitted recently.")

    report = UserReport.objects.create(
        reporter_auth_user_id=reporter_auth_user_id,
        reported_auth_user_id=target_auth_id,
        reported_group_id=group_id,
        category=clean_cat,
        description=clean_desc,
    )
    record_audit_event(
        actor_auth_user_id=reporter_auth_user_id,
        event_type="safety.report_submitted",
        event_reference=clean_cat,
    )
    return {
        "id": str(report.id),
        "category": report.category,
        "status": report.status,
        "created_at": report.created_at.isoformat(),
        "reference": clean_cat,
    }
