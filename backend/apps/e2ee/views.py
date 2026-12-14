"""Authenticated REST views for E2EE key registry, MLS Delivery Service, & verification."""

from __future__ import annotations

import uuid
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.db_context import rls_user_atomic
from apps.common.permissions import IsSupabaseAuthenticated
from apps.common.rate_limit import enforce_rate_limit
from apps.e2ee.serializers import (
    ApproveDeviceSerializer,
    ClaimBundlesSerializer,
    CommitMlsEpochSerializer,
    EncryptedBackupPutSerializer,
    PublishCallE2eeKeysSerializer,
    RegisterE2eeDeviceSerializer,
    UploadKeyPackagesSerializer,
    VerifyPeerIdentitySerializer,
)
from apps.e2ee.services import (
    E2eeConflictError,
    acknowledge_welcome,
    approve_pending_device,
    commit_mls_epoch,
    consume_device_provision_envelope,
    get_direct_conversation_e2ee_state,
    get_group_e2ee_state,
    list_call_sframe_key_envelopes,
    list_mls_commits,
    list_pending_welcomes_for_device,
    register_e2ee_device,
    revoke_e2ee_device,
    store_call_sframe_key_envelopes,
    store_or_get_encrypted_backup,
    upload_device_key_packages,
    verify_direct_conversation_peer,
)
from apps.messaging.realtime import dispatch_group_event_sync, user_group_name


class E2eeConflictAPIException(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "e2ee_conflict"
    default_detail = "Cryptographic epoch or state conflict."


def _translate_error(exc: Exception) -> APIException:
    if isinstance(exc, DjangoPermissionDenied):
        return PermissionDenied(str(exc))
    if isinstance(exc, DjangoValidationError):
        return ValidationError(exc.messages[0] if getattr(exc, "messages", None) else str(exc))
    return ValidationError(str(exc))


def _resolve_device_id(request: Request, explicit: uuid.UUID | None = None) -> uuid.UUID:
    raw = str(explicit) if explicit is not None else (
        request.headers.get("X-Client-Device-Id") or ""
    ).strip()
    if not raw:
        raise ValidationError("X-Client-Device-Id header or device_id is required.")
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise ValidationError("Invalid device_id UUID.") from exc


def resolve_optional_device_id(
    request: Request, explicit: uuid.UUID | None = None
) -> uuid.UUID | None:
    if explicit is not None:
        return explicit
    raw = (request.headers.get("X-Client-Device-Id") or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise ValidationError("Invalid X-Client-Device-Id UUID.") from exc


def _dispatch_ws_events(events: list[dict[str, Any]]) -> None:
    for ev in events:
        payload = ev.get("payload")
        if not isinstance(payload, dict):
            continue
        if ev.get("target_auth_user_id"):
            dispatch_group_event_sync(user_group_name(ev["target_auth_user_id"]), payload)
        elif ev.get("conversation_id"):
            dispatch_group_event_sync(f"conv_{ev['conversation_id']}", payload)
        elif ev.get("group_id"):
            dispatch_group_event_sync(f"grp_{ev['group_id']}", payload)


class E2eeDeviceRegisterView(APIView):
    """POST /api/v1/e2ee/devices/register/ — register public identity key & initial KeyPackages."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_dev_reg",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )
        ser = RegisterE2eeDeviceSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        header_device = (request.headers.get("X-Client-Device-Id") or "").strip()
        dev_id = d.get("device_id")
        if dev_id is None and header_device:
            try:
                dev_id = uuid.UUID(header_device)
            except ValueError as exc:
                raise ValidationError("Invalid X-Client-Device-Id header.") from exc

        try:
            with rls_user_atomic(principal.auth_user_id):
                res = register_e2ee_device(
                    auth_user_id=principal.auth_user_id,
                    device_id=dev_id,
                    device_label=d["device_label"],
                    platform=d["platform"],
                    ciphersuite=d["ciphersuite"],
                    identity_public_key_b64=d["identity_public_key_b64"],
                    signing_public_key_b64=d["signing_public_key_b64"],
                    proof_signature_b64=d["proof_signature_b64"],
                    key_packages=d["key_packages"],
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        _dispatch_ws_events(res.pop("ws_events", []))
        return Response(res, status=status.HTTP_201_CREATED)


class E2eeKeyPackagesUploadView(APIView):
    """POST /api/v1/e2ee/devices/key-packages/ — replenish single-use MLS KeyPackages."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_kp_upload",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        ser = UploadKeyPackagesSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = upload_device_key_packages(
                    auth_user_id=principal.auth_user_id,
                    device_id=d["device_id"],
                    key_packages=d["key_packages"],
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_201_CREATED)


class E2eeDeviceApproveView(APIView):
    """POST /api/v1/e2ee/devices/<uuid:device_id>/approve/ — approve pending device."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, device_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_dev_approve",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )
        ser = ApproveDeviceSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        approving_dev_id = _resolve_device_id(request, d.get("approving_device_id"))
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = approve_pending_device(
                    auth_user_id=principal.auth_user_id,
                    approving_device_id=approving_dev_id,
                    target_device_id=device_id,
                    endorsement_signature_b64=d.get("endorsement_signature_b64") or "",
                    provision_envelope=d.get("provision_envelope"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        _dispatch_ws_events(res.pop("ws_events", []))
        return Response(res, status=status.HTTP_200_OK)


class E2eeDeviceProvisionConsumeView(APIView):
    """GET /api/v1/e2ee/devices/<uuid:device_id>/provision/ — fetch wrapped provision payload."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, device_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_dev_prov",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                env = consume_device_provision_envelope(
                    auth_user_id=principal.auth_user_id,
                    device_id=device_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"provision": env}, status=status.HTTP_200_OK)


class E2eeDeviceRevokeView(APIView):
    """POST /api/v1/e2ee/devices/<uuid:device_id>/revoke/ — revoke device & trigger rekeys."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, device_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_dev_revoke",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = revoke_e2ee_device(
                    auth_user_id=principal.auth_user_id,
                    target_device_id=device_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        _dispatch_ws_events(res.pop("ws_events", []))
        return Response(res, status=status.HTTP_200_OK)


class ConversationE2eeStatusView(APIView):
    """GET /api/v1/e2ee/conversations/<uuid:conversation_id>/status/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_bundle_fetch",
            actor=str(principal.auth_user_id),
            limit=90,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = get_direct_conversation_e2ee_state(
                    conversation_id=conversation_id,
                    actor_auth_user_id=principal.auth_user_id,
                    claim_packages=False,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class ConversationE2eeClaimBundlesView(APIView):
    """POST /api/v1/e2ee/conversations/<uuid:conversation_id>/bundles/claim/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_bundle_claim",
            actor=str(principal.auth_user_id),
            limit=40,
            window_seconds=60,
        )
        ser = ClaimBundlesSerializer(data=request.data or {})
        ser.is_valid(raise_exception=True)
        target_ids = ser.validated_data.get("target_device_ids") or None
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = get_direct_conversation_e2ee_state(
                    conversation_id=conversation_id,
                    actor_auth_user_id=principal.auth_user_id,
                    claim_packages=True,
                    target_device_ids=target_ids,
                )
        except E2eeConflictError as exc:
            err = E2eeConflictAPIException(detail=str(exc), code=exc.code)
            return Response(
                {"error": {"code": exc.code, "message": str(exc)}, **exc.payload},
                status=err.status_code,
            )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class ConversationE2eeVerifyView(APIView):
    """POST /api/v1/e2ee/conversations/<uuid:conversation_id>/verify/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_verify",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        ser = VerifyPeerIdentitySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = verify_direct_conversation_peer(
                    conversation_id=conversation_id,
                    actor_auth_user_id=principal.auth_user_id,
                    expected_fingerprint=d.get("expected_fingerprint") or None,
                    expected_safety_number_60=d.get("expected_safety_number_60") or None,
                )
        except E2eeConflictError as exc:
            return Response(
                {"error": {"code": exc.code, "message": str(exc)}},
                status=status.HTTP_409_CONFLICT,
            )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class GroupE2eeStatusView(APIView):
    """GET /api/v1/e2ee/groups/<uuid:group_id>/status/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_bundle_fetch",
            actor=str(principal.auth_user_id),
            limit=90,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = get_group_e2ee_state(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    claim_packages=False,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class GroupE2eeClaimBundlesView(APIView):
    """POST /api/v1/e2ee/groups/<uuid:group_id>/bundles/claim/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_bundle_claim",
            actor=str(principal.auth_user_id),
            limit=40,
            window_seconds=60,
        )
        ser = ClaimBundlesSerializer(data=request.data or {})
        ser.is_valid(raise_exception=True)
        target_ids = ser.validated_data.get("target_device_ids") or None
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = get_group_e2ee_state(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    claim_packages=True,
                    target_device_ids=target_ids,
                )
        except E2eeConflictError as exc:
            return Response(
                {"error": {"code": exc.code, "message": str(exc)}, **exc.payload},
                status=status.HTTP_409_CONFLICT,
            )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class E2eeMlsCommitsView(APIView):
    """POST / GET /api/v1/e2ee/commits/ — strongly consistent MLS Delivery Service."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_commit_read",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        target_type = (request.query_params.get("target_type") or "").strip()
        raw_tid = (request.query_params.get("target_id") or "").strip()
        if target_type not in ("direct_conversation", "group") or not raw_tid:
            raise ValidationError("Valid target_type and target_id query parameters required.")
        try:
            target_id = uuid.UUID(raw_tid)
            after_epoch = max(0, int(request.query_params.get("after_epoch") or 0))
        except ValueError as exc:
            raise ValidationError("Invalid target_id or after_epoch.") from exc

        try:
            with rls_user_atomic(principal.auth_user_id):
                res = list_mls_commits(
                    target_type=target_type,
                    target_id=target_id,
                    auth_user_id=principal.auth_user_id,
                    after_epoch=after_epoch,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_commit_write",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        ser = CommitMlsEpochSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        sender_dev_id = _resolve_device_id(request, d.get("sender_device_id"))
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = commit_mls_epoch(
                    auth_user_id=principal.auth_user_id,
                    sender_device_id=sender_dev_id,
                    target_type=d["target_type"],
                    target_id=d["target_id"],
                    expected_epoch=d["expected_epoch"],
                    commit_kind=d["commit_kind"],
                    commit_b64=d["commit_b64"],
                    ratchet_tree_b64=d.get("ratchet_tree_b64") or "",
                    welcomes=d.get("welcomes") or [],
                    consumed_key_package_hashes=d.get("consumed_key_package_hashes") or [],
                )
        except E2eeConflictError as exc:
            return Response(
                {"error": {"code": exc.code, "message": str(exc)}, **exc.payload},
                status=status.HTTP_409_CONFLICT,
            )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        _dispatch_ws_events(res.pop("ws_events", []))
        return Response(res, status=status.HTTP_201_CREATED)


class E2eePendingWelcomesView(APIView):
    """GET /api/v1/e2ee/welcomes/pending/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_welcome_read",
            actor=str(principal.auth_user_id),
            limit=90,
            window_seconds=60,
        )
        dev_id = _resolve_device_id(request)
        try:
            with rls_user_atomic(principal.auth_user_id):
                items = list_pending_welcomes_for_device(
                    auth_user_id=principal.auth_user_id,
                    device_id=dev_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"welcomes": items}, status=status.HTTP_200_OK)


class E2eeWelcomeAckView(APIView):
    """POST /api/v1/e2ee/welcomes/<uuid:welcome_id>/ack/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, welcome_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_welcome_ack",
            actor=str(principal.auth_user_id),
            limit=90,
            window_seconds=60,
        )
        dev_id = _resolve_device_id(request)
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = acknowledge_welcome(
                    auth_user_id=principal.auth_user_id,
                    device_id=dev_id,
                    welcome_id=welcome_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class E2eeEncryptedBackupView(APIView):
    """GET / PUT / DELETE /api/v1/e2ee/backup/ — zero-knowledge client-encrypted backup."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_backup_read",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        with rls_user_atomic(principal.auth_user_id):
            res = store_or_get_encrypted_backup(auth_user_id=principal.auth_user_id, method="GET")
        return Response({"backup": res}, status=status.HTTP_200_OK)

    def put(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_backup_write",
            actor=str(principal.auth_user_id),
            limit=15,
            window_seconds=60,
        )
        ser = EncryptedBackupPutSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = store_or_get_encrypted_backup(
                    auth_user_id=principal.auth_user_id,
                    method="PUT",
                    payload=ser.validated_data,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"backup": res}, status=status.HTTP_200_OK)

    def delete(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_backup_write",
            actor=str(principal.auth_user_id),
            limit=15,
            window_seconds=60,
        )
        with rls_user_atomic(principal.auth_user_id):
            res = store_or_get_encrypted_backup(
                auth_user_id=principal.auth_user_id, method="DELETE"
            )
        return Response(res, status=status.HTTP_200_OK)


class CallE2eeKeysView(APIView):
    """GET / POST /api/v1/calls/<uuid:call_id>/e2ee-keys/ — wrapped SFrame key distribution."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_call_keys_read",
            actor=str(principal.auth_user_id),
            limit=90,
            window_seconds=60,
        )
        dev_id = _resolve_device_id(request)
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = list_call_sframe_key_envelopes(
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                    device_id=dev_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="e2ee_call_keys_write",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        ser = PublishCallE2eeKeysSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        sender_dev_id = _resolve_device_id(request, d.get("sender_device_id"))
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = store_call_sframe_key_envelopes(
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                    sender_device_id=sender_dev_id,
                    key_epoch=d["key_epoch"],
                    expected_sframe_key_epoch=d.get("expected_sframe_key_epoch"),
                    mls_epoch=d.get("mls_epoch", 0),
                    envelopes=d["envelopes"],
                )
        except E2eeConflictError as exc:
            return Response(
                {"error": {"code": exc.code, "message": str(exc)}, **exc.payload},
                status=status.HTTP_409_CONFLICT,
            )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        _dispatch_ws_events(res.pop("ws_events", []))
        return Response(res, status=status.HTTP_201_CREATED)
