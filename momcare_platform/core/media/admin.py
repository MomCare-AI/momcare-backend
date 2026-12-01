"""Read-only admin for documents and extraction jobs. Documents are never
deleted from here (records are never physically deleted; the API soft-deletes
and ``cleanup_media`` removes the bytes)."""

from django.contrib import admin

from momcare_platform.core.media.models import DocumentExtraction, MediaAsset


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MediaAsset)
class MediaAssetAdmin(_ReadOnly):
    list_display = (
        "id",
        "category",
        "purpose",
        "organization",
        "mime_type",
        "size_bytes",
        "attached_at",
        "is_deleted",
    )
    list_filter = ("category", "purpose", "is_deleted")
    exclude = ("file",)


@admin.register(DocumentExtraction)
class DocumentExtractionAdmin(_ReadOnly):
    list_display = ("id", "purpose", "status", "engine", "organization", "total_ms", "created_at")
    list_filter = ("purpose", "status", "engine")
    exclude = ("fields", "lines")
