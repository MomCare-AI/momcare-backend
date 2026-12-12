from django.contrib import admin

from momcare_platform.modules.pregnancy.vitals.models import (
    DataBound,
    DataBoundChange,
    Device,
    DeviceCalibrationCheck,
    DeviceEvent,
    DeviceModel,
    DeviceModelValidation,
    RiskAssessment,
    VitalReading,
)


@admin.register(DeviceModel)
class DeviceModelAdmin(admin.ModelAdmin):
    list_display = ["manufacturer", "model_name", "clinically_validated", "validated_firmware", "is_active"]
    list_filter = ["clinically_validated", "is_active"]
    search_fields = ["manufacturer", "model_name"]
    # Phase 15: only an evidence-backed validation (console, approvals.py)
    # changes these; a checkbox here would bypass the evidence.
    readonly_fields = ["clinically_validated", "validated_firmware"]

    def has_delete_permission(self, request, obj=None):
        # Retired (is_active), never erased.
        return False


class _ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DeviceModelValidation)
class DeviceModelValidationAdmin(_ReadOnlyAdmin):
    """Granted and revoked through the console only (audit trail, evidence checks)."""

    list_display = ["device_model", "firmware_version", "evidence_kind", "validated_at", "revoked_at"]
    list_filter = ["evidence_kind"]


@admin.register(DeviceCalibrationCheck)
class DeviceCalibrationCheckAdmin(_ReadOnlyAdmin):
    """Recorded by clinicians through the API; never typed in or edited here."""

    list_display = ["measured_at", "device", "organization", "match_status", "diff_systolic", "voided_at"]
    list_filter = ["match_status", "organization"]


@admin.register(DeviceEvent)
class DeviceEventAdmin(admin.ModelAdmin):
    """Append-only history: readable, never typed in, edited or deleted."""

    list_display = ["created_at", "device", "event_type", "organization", "resolved_at"]
    list_filter = ["event_type", "organization"]
    search_fields = ["device__serial_number"]
    readonly_fields = [f.name for f in DeviceEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = [
        "serial_number",
        "organization",
        "model",
        "status",
        "wearer",
        "acquisition",
        "assigned_at",
        "paired_at",
        "last_data_at",
        "battery_pct",
    ]
    list_filter = ["status", "acquisition", "organization", "connection_status"]
    search_fields = ["serial_number", "assigned_pregnancy__patient__mrn"]
    readonly_fields = [
        "assigned_at",
        "paired_at",
        "last_seen_at",
        "last_data_at",
        "battery_pct",
        "firmware",
        "connection_status",
        "created_at",
        "updated_at",
    ]

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            # Assignment, status and ownership change only through their services
            # (assign/pair checks the hospital and writes the DeviceEvent; the
            # NGO band programme has its own state machine).
            fields += [
                "assigned_pregnancy",
                "status",
                "organization",
                "owner_ngo",
                "ngo_status",
                "loaned_organization",
            ]
        return fields

    def has_delete_permission(self, request, obj=None):
        # Bands are deactivated, never erased.
        return False

    @admin.display(description="Worn by")
    def wearer(self, obj: Device):
        return obj.assigned_pregnancy.patient.full_name if obj.assigned_pregnancy else "—"


@admin.register(RiskAssessment)
class RiskAssessmentAdmin(admin.ModelAdmin):
    list_display = [
        "assessed_at",
        "patient",
        "risk_level",
        "final_risk_level",
        "safety_net_level",
        "final_source",
        "previous_risk_level",
        "confirmed_risk_level",
        "review_status",
        "flagged_for_review",
        "verified_by",
    ]
    list_filter = ["risk_level", "final_risk_level", "review_status", "flagged_for_review", "assessed_at"]
    search_fields = ["pregnancy__patient__mrn", "pregnancy__patient__last_name"]
    readonly_fields = [f.name for f in RiskAssessment._meta.fields]
    date_hierarchy = "assessed_at"

    @admin.display(description="Patient")
    def patient(self, obj: RiskAssessment):
        return obj.pregnancy.patient.full_name

    def has_add_permission(self, request):
        # Assessments are produced by the scoring engine, never typed in.
        return False

    def has_change_permission(self, request, obj=None):
        # Not editable: a correction is a new reading (its own assessment).
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VitalReading)
class VitalReadingAdmin(admin.ModelAdmin):
    list_display = [
        "recorded_at",
        "patient",
        "source",
        "systolic_bp",
        "diastolic_bp",
        "heart_rate",
        "body_temp_f",
        "hemoglobin",
        "blood_glucose",
    ]
    list_filter = ["source", "recorded_at"]
    search_fields = ["pregnancy__patient__mrn", "pregnancy__patient__last_name"]
    readonly_fields = [f.name for f in VitalReading._meta.fields]
    date_hierarchy = "recorded_at"

    @admin.display(description="Patient")
    def patient(self, obj: VitalReading):
        return obj.pregnancy.patient.full_name

    def has_add_permission(self, request):
        # Readings arrive through the API, which records who submitted them
        # and which device. Hand-adding one here would produce an observation
        # with no provenance.
        return False

    def has_change_permission(self, request, obj=None):
        # An observation of what happened at a moment in time is not editable;
        # a correction is a new reading.
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DataBound)
class DataBoundAdmin(admin.ModelAdmin):
    """Read-only: a bound changes only through the API, which validates it
    against the severe lines and writes the history row. An edit here would
    skip both."""

    list_display = ["metric", "level", "organization", "location", "patient", "normal_min", "normal_max", "updated_at"]
    list_filter = ["metric", "organization"]
    readonly_fields = [f.name for f in DataBound._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DataBoundChange)
class DataBoundChangeAdmin(admin.ModelAdmin):
    """Append-only history; never edited or deleted."""

    list_display = ["changed_at", "level", "metric", "old_min", "old_max", "new_min", "new_max", "changed_by"]
    list_filter = ["level", "metric", "organization"]
    readonly_fields = [f.name for f in DataBoundChange._meta.fields]
    date_hierarchy = "changed_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
