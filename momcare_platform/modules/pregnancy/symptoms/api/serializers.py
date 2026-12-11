from __future__ import annotations

from rest_framework import serializers

from momcare_platform.modules.pregnancy.symptoms import catalogue
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport

NOTE_MAX = 1000


def _signs(codes, display=None) -> list[dict]:
    return [
        catalogue.sign_as_shown(catalogue.SIGNS_BY_CODE[c], display) for c in codes if c in catalogue.SIGNS_BY_CODE
    ]


class SymptomReportCreateSerializer(serializers.Serializer):
    signs = serializers.ListField(
        child=serializers.ChoiceField(choices=sorted(catalogue.SIGNS_BY_CODE)), required=False, max_length=12
    )
    note = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX, trim_whitespace=True)
    # Optional: her app's id for this report; a retry answers the stored one.
    client_id = serializers.UUIDField(required=False)

    def validate(self, attrs):
        if not attrs.get("signs") and not (attrs.get("note") or "").strip():
            raise serializers.ValidationError({"signs": ["Choose at least one sign or write how you are feeling."]})
        return attrs


class SymptomReportSerializer(serializers.ModelSerializer):
    """Staff view: everything, including the vitals snapshot and the alert."""

    signs = serializers.SerializerMethodField()
    severity_display = serializers.CharField(source="get_severity_display", read_only=True)
    patient_id = serializers.UUIDField(read_only=True)
    pregnancy_id = serializers.UUIDField(read_only=True)
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    alert_id = serializers.UUIDField(read_only=True, allow_null=True)
    alert_status = serializers.CharField(source="alert.status", read_only=True, default=None)
    alert_level = serializers.CharField(source="alert.level", read_only=True, default=None)

    class Meta:
        model = SymptomReport
        fields = [
            "id",
            "patient_id",
            "pregnancy_id",
            "patient_name",
            "signs",
            "note",
            "severity",
            "severity_display",
            "vitals_snapshot",
            "alert_id",
            "alert_status",
            "alert_level",
            "reported_at",
        ]
        read_only_fields = fields

    def get_signs(self, obj) -> list[dict]:
        return _signs(obj.signs)


class MySymptomReportSerializer(serializers.ModelSerializer):
    """Hers: what she sent and what to do -- no alert internals or staff state."""

    signs = serializers.SerializerMethodField()
    advice = serializers.SerializerMethodField()
    care_team_alerted = serializers.SerializerMethodField()

    class Meta:
        model = SymptomReport
        fields = ["id", "signs", "note", "severity", "advice", "care_team_alerted", "reported_at"]
        read_only_fields = fields

    # Phase 20: her own view reads the published wording (``display`` in the
    # context, built once per request); staff serializers keep the code's.
    def get_signs(self, obj) -> list[dict]:
        return _signs(obj.signs, self.context.get("display"))

    def get_advice(self, obj) -> dict:
        return catalogue.advice_for(obj.signs or [], obj.severity, self.context.get("display"))

    def get_care_team_alerted(self, obj) -> bool:
        return obj.alert_id is not None
