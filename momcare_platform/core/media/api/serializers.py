from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset

# The poll interval the roadmap gives the client (D10): every 1-2 s.
POLL_AFTER_MS = 1500


def person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "name": user.full_name or user.email}


class MediaAssetSerializer(serializers.ModelSerializer):
    category_display = serializers.CharField(source="get_category_display", read_only=True)
    patient_id = serializers.UUIDField(source="patient.id", read_only=True, default=None)
    uploaded_by = serializers.SerializerMethodField()
    attached = serializers.BooleanField(source="is_attached", read_only=True)

    class Meta:
        model = MediaAsset
        fields = [
            "id",
            "patient_id",
            "category",
            "category_display",
            "purpose",
            "description",
            "mime_type",
            "size_bytes",
            "page_count",
            "sha256",
            "original_filename",
            "uploaded_by",
            "attached",
            "attached_at",
            "expires_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_uploaded_by(self, obj):
        return person(related_or_none(obj, "uploaded_by"))


class DocumentExtractionSerializer(serializers.ModelSerializer):
    document_id = serializers.UUIDField(source="asset_id", read_only=True)
    poll_after_ms = serializers.SerializerMethodField()

    class Meta:
        model = DocumentExtraction
        fields = [
            "id",
            "document_id",
            "purpose",
            "status",
            "fields",
            "lines",
            "engine",
            "languages",
            "error_code",
            "error",
            "created_at",
            "started_at",
            "finished_at",
            "ocr_ms",
            "total_ms",
            "poll_after_ms",
        ]
        read_only_fields = fields

    def get_poll_after_ms(self, obj):
        return None if obj.is_finished else POLL_AFTER_MS


class UploadSerializer(serializers.Serializer):
    """Multipart: the file itself is checked by ``validation.check_upload``."""

    file = serializers.FileField(allow_empty_file=False)


class PatientDocumentUploadSerializer(UploadSerializer):
    patient = serializers.UUIDField()
    # A hospital's licence is not a patient document (Phase 9 has its own
    # upload), nor is an NGO's application document (Phase 10A).
    category = serializers.ChoiceField(
        choices=[
            c
            for c in MediaAsset.CATEGORY_CHOICES
            if c[0] not in (MediaAsset.CATEGORY_HOSPITAL_LICENCE, MediaAsset.CATEGORY_NGO_DOCUMENT)
        ]
    )
    description = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class PrefillExtractionSerializer(UploadSerializer):
    purpose = serializers.ChoiceField(
        choices=[
            (DocumentExtraction.PURPOSE_ID_DOCUMENT, "Identity pre-fill"),
            (DocumentExtraction.PURPOSE_PREGNANCY_RECORD, "Pregnancy pre-fill"),
        ]
    )
