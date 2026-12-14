"""URL routing for Phase 07 private media upload, verification, download & group photo APIs."""

from django.urls import path

from apps.media.views import (
    GroupPhotoView,
    MediaDownloadView,
    MediaUploadSessionCancelView,
    MediaUploadSessionCompleteView,
    MediaUploadSessionCreateView,
)

urlpatterns = [
    path(
        "media/upload-sessions/",
        MediaUploadSessionCreateView.as_view(),
        name="api-media-upload-create",
    ),
    path(
        "media/upload-sessions/<uuid:attachment_id>/complete/",
        MediaUploadSessionCompleteView.as_view(),
        name="api-media-upload-complete",
    ),
    path(
        "media/upload-sessions/<uuid:attachment_id>/",
        MediaUploadSessionCancelView.as_view(),
        name="api-media-upload-cancel",
    ),
    path(
        "media/<uuid:attachment_id>/download/",
        MediaDownloadView.as_view(),
        name="api-media-download",
    ),
    path(
        "groups/<uuid:group_id>/photo/",
        GroupPhotoView.as_view(),
        name="api-group-photo",
    ),
]
