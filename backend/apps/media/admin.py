from django.contrib import admin

from apps.media.models import MediaAttachment


@admin.register(MediaAttachment)
class MediaAttachmentAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "target_type",
        "media_category",
        "status",
        "scan_status",
        "declared_size_bytes",
        "created_at",
    )
    list_filter = ("target_type", "media_category", "status", "scan_status")
    readonly_fields = (
        "id",
        "uploader_auth_user_id",
        "storage_object_key",
        "thumbnail_object_key",
        "sha256_hex",
        "created_at",
        "updated_at",
    )

    def has_view_permission(self, request, obj=None) -> bool:  # type: ignore[override]
        return bool(request.user and request.user.is_superuser)
