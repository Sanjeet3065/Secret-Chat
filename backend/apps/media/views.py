"""Strict REST API views for authorized media upload, verification, downloads & group photos."""

from __future__ import annotations

import uuid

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
from apps.groups.services import group_ws_channel_name
from apps.media.serializers import CreateUploadSessionSerializer
from apps.media.services import (
    authorize_group_photo_download,
    authorize_media_download,
    cancel_or_delete_upload_session,
    complete_upload_session,
    create_upload_session,
    remove_group_photo,
)
from apps.media.storage import StorageUnavailableError
from apps.messaging.realtime import dispatch_group_event_sync, user_group_name


class ServiceUnavailableAPIException(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Media storage service is temporarily unavailable or unconfigured."
    default_code = "storage_not_configured"


def _translate_media_error(exc: Exception) -> Exception:
    if isinstance(exc, DjangoPermissionDenied):
        return PermissionDenied(str(exc))
    if isinstance(exc, DjangoValidationError):
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        return ValidationError({"detail": msg})
    if isinstance(exc, StorageUnavailableError):
        return ServiceUnavailableAPIException(str(exc))
    return exc


class MediaUploadSessionCreateView(APIView):
    """POST /api/v1/media/upload-sessions/ — authorize and issue short-lived signed upload URL."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="media_upload_init",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        serializer = CreateUploadSessionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data

        try:
            with rls_user_atomic(principal.auth_user_id):
                payload = create_upload_session(
                    uploader_auth_user_id=principal.auth_user_id,
                    target_type=v["target_type"],
                    target_id=v["target_id"],
                    media_category=v["media_category"],
                    filename=v.get("filename") or "encrypted.bin",
                    declared_mime_type=v.get("declared_mime_type") or "application/octet-stream",
                    size_bytes=v["size_bytes"],
                    client_upload_id=v.get("client_upload_id", ""),
                    duration_ms=v.get("duration_ms"),
                    encryption_scheme=v.get("encryption_scheme", "server_managed_storage"),
                    ciphertext_sha256=v.get("ciphertext_sha256", ""),
                    has_encrypted_thumbnail=bool(v.get("has_encrypted_thumbnail", False)),
                    thumbnail_size_bytes=v.get("thumbnail_size_bytes"),
                    client_exif_stripped=bool(v.get("exif_stripped", True)),
                )
        except (DjangoPermissionDenied, DjangoValidationError, StorageUnavailableError) as exc:
            raise _translate_media_error(exc) from exc

        return Response(payload, status=status.HTTP_201_CREATED)


class MediaUploadSessionCompleteView(APIView):
    """POST /api/v1/media/upload-sessions/<uuid:attachment_id>/complete/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, attachment_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="media_upload_complete",
            actor=str(principal.auth_user_id),
            limit=40,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = complete_upload_session(
                    attachment_id=attachment_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError, StorageUnavailableError) as exc:
            if isinstance(exc, DjangoValidationError):
                msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
                dispatch_group_event_sync(
                    user_group_name(principal.auth_user_id),
                    {
                        "type": "media.upload.rejected",
                        "attachment_id": str(attachment_id),
                        "reason": msg,
                    },
                )
            raise _translate_media_error(exc) from exc

        att_dto = result["attachment"]
        if result.get("rejected"):
            msg = str(result.get("error_detail") or "Uploaded file failed verification.")
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "media.upload.rejected",
                    "attachment_id": str(attachment_id),
                    "reason": msg,
                },
            )
            raise ValidationError({"detail": msg})

        if att_dto["status"] == "ready":
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "media.upload.ready",
                    "attachment": att_dto,
                },
            )
        elif att_dto["status"] == "pending_scan":
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "media.scan.updated",
                    "attachment_id": att_dto["id"],
                    "status": att_dto["status"],
                    "scan_status": att_dto["scan_status"],
                },
            )

        if result.get("group_photo_updated") and result.get("group_id"):
            dispatch_group_event_sync(
                group_ws_channel_name(result["group_id"]),
                {
                    "type": "group.updated",
                    "group_id": result["group_id"],
                    "reason": "photo_updated",
                },
            )

        return Response(att_dto, status=status.HTTP_200_OK)


class MediaUploadSessionCancelView(APIView):
    """DELETE /api/v1/media/upload-sessions/<uuid:attachment_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def delete(self, request: Request, attachment_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="media_upload_cancel",
            actor=str(principal.auth_user_id),
            limit=40,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = cancel_or_delete_upload_session(
                    attachment_id=attachment_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError, StorageUnavailableError) as exc:
            raise _translate_media_error(exc) from exc

        dispatch_group_event_sync(
            user_group_name(principal.auth_user_id),
            {"type": "media.attachment.deleted", "attachment_id": str(attachment_id)},
        )
        return Response(res, status=status.HTTP_200_OK)


class MediaDownloadView(APIView):
    """GET /api/v1/media/<uuid:attachment_id>/download/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, attachment_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="media_download",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        variant = (request.query_params.get("variant") or "original").strip().lower()
        if variant not in {"original", "thumbnail"}:
            raise ValidationError({"variant": "Variant must be 'original' or 'thumbnail'."})
        force_dl = (request.query_params.get("download") or "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        try:
            with rls_user_atomic(principal.auth_user_id):
                payload = authorize_media_download(
                    attachment_id=attachment_id,
                    requester_auth_user_id=principal.auth_user_id,
                    variant=variant,
                    force_download=force_dl,
                )
        except (DjangoPermissionDenied, DjangoValidationError, StorageUnavailableError) as exc:
            raise _translate_media_error(exc) from exc

        return Response(payload, status=status.HTTP_200_OK)


class GroupPhotoView(APIView):
    """GET / DELETE /api/v1/groups/<uuid:group_id>/photo/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_photo_get",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        variant = (request.query_params.get("variant") or "thumbnail").strip().lower()
        if variant not in {"original", "thumbnail"}:
            raise ValidationError({"variant": "Variant must be 'original' or 'thumbnail'."})
        try:
            with rls_user_atomic(principal.auth_user_id):
                payload = authorize_group_photo_download(
                    group_id=group_id,
                    requester_auth_user_id=principal.auth_user_id,
                    variant=variant,
                )
        except (DjangoPermissionDenied, DjangoValidationError, StorageUnavailableError) as exc:
            raise _translate_media_error(exc) from exc
        return Response(payload, status=status.HTTP_200_OK)

    def delete(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_photo_del",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = remove_group_photo(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError, StorageUnavailableError) as exc:
            raise _translate_media_error(exc) from exc

        dispatch_group_event_sync(
            group_ws_channel_name(group_id),
            {"type": "group.updated", "group_id": str(group_id), "reason": "photo_removed"},
        )
        return Response(res, status=status.HTTP_200_OK)
