from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.media.api.serializers import MediaAssetSerializer, person
from momcare_platform.core.media.ocr.parsers import ANALYTES_BY_CODE
from momcare_platform.modules.pregnancy.labs import checks, services
from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview


def _patient(patient) -> dict:
    return {
        "id": str(patient.pk),
        "full_name": patient.full_name,
        "date_of_birth": patient.date_of_birth,
        "mrn": patient.mrn,
    }


class LabReviewSerializer(serializers.ModelSerializer):
    patient = serializers.SerializerMethodField()
    pregnancy_id = serializers.UUIDField(read_only=True)
    document_id = serializers.UUIDField(read_only=True)
    extraction_id = serializers.UUIDField(read_only=True)
    extraction_status = serializers.CharField(source="extraction.status", read_only=True, default=None)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    uploaded_by = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()

    class Meta:
        model = LabReview
        fields = [
            "id",
            "patient",
            "pregnancy_id",
            "document_id",
            "extraction_id",
            "extraction_status",
            "source",
            "status",
            "status_display",
            "uploaded_by",
            "reviewed_by",
            "reviewed_at",
            "reject_reason",
            "auto_check",
            # Null until the after-OCR checks have run (labs/checks.py): the
            # portal keeps refreshing until then.
            "checked_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_patient(self, obj):
        return _patient(obj.patient)

    def get_uploaded_by(self, obj):
        return person(related_or_none(obj, "uploaded_by"))

    def get_reviewed_by(self, obj):
        return person(related_or_none(obj, "reviewed_by"))


class LabReviewDetailSerializer(LabReviewSerializer):
    fields_ = serializers.SerializerMethodField(method_name="get_current_fields")
    document = MediaAssetSerializer(read_only=True)
    extraction = serializers.SerializerMethodField()
    name_on_report = serializers.SerializerMethodField()
    # match | mismatch | unclear | not_found, from what OCR read (labs/checks.py).
    name_check = serializers.SerializerMethodField()
    edited_by = serializers.SerializerMethodField()
    results = serializers.SerializerMethodField()

    class Meta(LabReviewSerializer.Meta):
        fields = [
            *LabReviewSerializer.Meta.fields,
            "fields_",
            "name_on_report",
            "name_check",
            "document",
            "extraction",
            "edited_by",
            "edited_at",
            "results",
        ]
        read_only_fields = fields

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["fields"] = data.pop("fields_")
        return data

    def get_current_fields(self, obj):
        return services.current_fields(obj)

    def get_name_on_report(self, obj):
        found = services.current_fields(obj).get("patient_name")
        return found.get("value") if isinstance(found, dict) else None

    def get_name_check(self, obj):
        return checks.name_check(obj)["status"]

    def get_extraction(self, obj):
        e = obj.extraction
        if e is None:
            return None
        return {
            "id": str(e.pk),
            "status": e.status,
            "engine": e.engine,
            "error_code": e.error_code,
            "error": e.error,
            "finished_at": e.finished_at,
            "lines": e.lines,
        }

    def get_edited_by(self, obj):
        return person(related_or_none(obj, "edited_by"))

    def get_results(self, obj):
        return LabResultSerializer(obj.results.prefetch_related("verified_by").all(), many=True).data


class LabResultSerializer(serializers.ModelSerializer):
    analyte_label = serializers.SerializerMethodField()
    out_of_reference = serializers.BooleanField(read_only=True, allow_null=True)
    verified_by = serializers.SerializerMethodField()
    patient_id = serializers.UUIDField(read_only=True)
    pregnancy_id = serializers.UUIDField(read_only=True)
    lab_review_id = serializers.UUIDField(read_only=True)
    source_document_id = serializers.UUIDField(read_only=True)
    vital_reading_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = LabResult
        fields = [
            "id",
            "patient_id",
            "pregnancy_id",
            "lab_review_id",
            "source_document_id",
            "analyte",
            "analyte_label",
            "value",
            "unit",
            "original_value",
            "original_unit",
            "reference_low",
            "reference_high",
            "reference_text",
            "out_of_reference",
            "collected_on",
            "glucose_context",
            "verified_by",
            "verified_at",
            "vital_reading_id",
        ]
        read_only_fields = fields

    def get_analyte_label(self, obj):
        analyte = ANALYTES_BY_CODE.get(obj.analyte)
        return analyte.label if analyte else obj.analyte

    def get_verified_by(self, obj):
        return person(related_or_none(obj, "verified_by"))


class MyLabResultSerializer(LabResultSerializer):
    """Hers: no staff names, no review or reading ids."""

    class Meta(LabResultSerializer.Meta):
        fields = [
            f
            for f in LabResultSerializer.Meta.fields
            if f not in ("verified_by", "lab_review_id", "vital_reading_id", "patient_id")
        ]
        read_only_fields = fields


class LabUploadSerializer(serializers.Serializer):
    file = serializers.FileField(allow_empty_file=False)


class StaffLabUploadSerializer(LabUploadSerializer):
    patient = serializers.UUIDField()


class FieldsUpdateSerializer(serializers.Serializer):
    """The clinician's working copy. Checked loosely here (it is a draft);
    Verify applies the full checks."""

    collected_on = serializers.DateField(required=False, allow_null=True)
    results = serializers.ListField(child=serializers.DictField(), max_length=40)


class VerifySerializer(serializers.Serializer):
    """Optional: without them, Verify uses the review's current fields."""

    collected_on = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    results = serializers.ListField(child=serializers.DictField(), required=False, max_length=40)


class RejectSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=3, max_length=500)
    # A report staff filed under the wrong woman: its file is removed from her
    # record (ignored for her own upload, which stays hers).
    wrong_patient = serializers.BooleanField(default=False)
