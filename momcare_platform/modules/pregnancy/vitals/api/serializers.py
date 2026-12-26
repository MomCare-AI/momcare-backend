from rest_framework import serializers

from momcare_platform.core.common.validators import (
    GLUCOSE_CONTEXT_CHOICES,
    REASON_MAX,
    VITAL_LIMITS,
    ValidatedFieldsMixin,
    check_text_length,
    validate_recorded_at,
    vital_range_message,
)
from momcare_platform.modules.pregnancy.vitals.models import (
    Device,
    DeviceEvent,
    DeviceModel,
    RiskAssessment,
    VitalReading,
)

# Every value-carrying field on VitalReading: the 9 the risk model trains on,
# plus SpO2 and respiratory rate (Phase 3), which only the safety net reads.
# One list so the create serializer and the view stay in sync with the model.
VITAL_FIELDS = [
    "age",
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "body_temp_f",
    "hemoglobin",
    "blood_glucose",
    "stress_score",
    "phys_activity_score",
    "spo2",
    "respiratory_rate",
]

# Physiologically-plausible bounds, not alarm levels -- one table for the whole
# platform, in core/common/validators.py (VITAL_LIMITS), served to clients by
# GET /api/meta/validation-rules/. See its comment for why that table and not
# the older, slightly different one that used to live here.
VITAL_BOUNDS = {field: (low, high) for field, (low, high, _unit, _label) in VITAL_LIMITS.items()}


def _bounded(field: str, *, integer: bool = False):
    low, high = VITAL_BOUNDS[field]
    message = vital_range_message(field)
    if integer:
        return serializers.IntegerField(
            required=False,
            allow_null=True,
            min_value=int(low),
            max_value=int(high),
            error_messages={"min_value": message, "max_value": message},
        )
    return serializers.DecimalField(
        max_digits=6,
        decimal_places=2,
        required=False,
        allow_null=True,
        min_value=low,
        max_value=high,
        error_messages={"min_value": message, "max_value": message},
    )


class VitalReadingSerializer(serializers.ModelSerializer):
    source_display = serializers.CharField(source="get_source_display", read_only=True)

    class Meta:
        model = VitalReading
        fields = [
            "id",
            *VITAL_FIELDS,
            "glucose_context",
            "source",
            "source_display",
            "recorded_at",
            "device",
            # Phase 5: band windows (null/blank on manual readings).
            "window_start",
            "window_end",
            "window_quality",
            "sample_counts",
            "unverified_device",
            "steps",
            "sleep_minutes",
        ]
        read_only_fields = fields


class PatientVitalReadingSerializer(VitalReadingSerializer):
    """A reading as its owner sees it: the values and when, without the internal device id."""

    class Meta(VitalReadingSerializer.Meta):
        fields = [f for f in VitalReadingSerializer.Meta.fields if f != "device"]
        read_only_fields = fields


class VitalReadingCreateSerializer(serializers.Serializer):
    """One reading event, from a device or entered by staff.

    Every vital is optional — a reading event does not have to carry all 9
    every time (hemoglobin in particular usually will not, since it comes
    from a monthly lab report, not the band). At least one must be present,
    or there is nothing to record.

    ``pregnancy`` is never accepted here — it comes from the URL and is scoped
    to the caller's hospital, so a reading cannot be filed against someone
    else's patient.

    Each vital is bounded to a physiologically-plausible range (see
    ``VITAL_BOUNDS``) — wide enough that a genuine extreme emergency reading
    is always accepted, tight enough to reject a data-entry mistake (a heart
    rate of "1000") at the door rather than discovering it later and needing
    to rescore.
    """

    age = _bounded("age", integer=True)
    systolic_bp = _bounded("systolic_bp")
    diastolic_bp = _bounded("diastolic_bp")
    heart_rate = _bounded("heart_rate")
    body_temp_f = _bounded("body_temp_f")
    hemoglobin = _bounded("hemoglobin")
    blood_glucose = _bounded("blood_glucose")
    stress_score = _bounded("stress_score")
    phys_activity_score = _bounded("phys_activity_score")
    spo2 = _bounded("spo2")
    respiratory_rate = _bounded("respiratory_rate")
    # When the glucose sample was taken; decides the safety net's glucose bands.
    # Optional: a glucose value without it is stored as "unknown" and scored
    # with the random bands, never the stricter fasting ones.
    glucose_context = serializers.ChoiceField(choices=GLUCOSE_CONTEXT_CHOICES, required=False, allow_blank=True)
    # Always required, never inferred — see VitalReading's own docstring on
    # why a device being assigned does not mean these particular numbers
    # came from it.
    source = serializers.ChoiceField(choices=VitalReading.MANUAL_ENTRY_SOURCES)
    recorded_at = serializers.DateTimeField(required=False, validators=[validate_recorded_at])

    def validate(self, attrs):
        # Both halves or neither: a systolic with no diastolic is not a blood
        # pressure, and a rule evaluating 140/? cannot decide.
        systolic = attrs.get("systolic_bp")
        diastolic = attrs.get("diastolic_bp")
        if (systolic is None) != (diastolic is None):
            raise serializers.ValidationError(
                {"diastolic_bp": "Blood pressure needs both systolic and diastolic values."},
            )
        if systolic is not None and systolic <= diastolic:
            raise serializers.ValidationError(
                {"systolic_bp": "Systolic pressure must be higher than diastolic."},
            )

        if not any(attrs.get(field) is not None for field in VITAL_FIELDS):
            raise serializers.ValidationError("At least one vital must be provided.")

        if attrs.get("blood_glucose") is None:
            if attrs.get("glucose_context"):
                raise serializers.ValidationError(
                    {"glucose_context": "glucose_context needs a blood_glucose value."},
                )
            attrs["glucose_context"] = ""
        elif not attrs.get("glucose_context"):
            attrs["glucose_context"] = "unknown"

        return attrs


class DeviceModelSerializer(ValidatedFieldsMixin, serializers.ModelSerializer):
    """A band make/model in the platform catalogue (Phase 5)."""

    field_rules = {"manufacturer": "org_name", "model_name": "label"}

    vitals_supported = serializers.ListField(
        child=serializers.ChoiceField(choices=DeviceModel.VITAL_CHOICES),
        required=False,
        allow_empty=True,
    )
    is_approved = serializers.BooleanField(read_only=True)
    device_count = serializers.SerializerMethodField()
    active_validations = serializers.SerializerMethodField()

    def validate_notes(self, value):
        return check_text_length(value, REASON_MAX)

    class Meta:
        model = DeviceModel
        fields = [
            "id",
            "manufacturer",
            "model_name",
            "vitals_supported",
            "clinically_validated",
            "validated_firmware",
            "active_validations",
            "is_approved",
            "notes",
            "is_active",
            "device_count",
            "created_at",
            "updated_at",
        ]
        # Phase 15: ``clinically_validated`` / ``validated_firmware`` follow
        # the evidence-backed validations (``.../validations/``), never input.
        read_only_fields = [
            "id",
            "clinically_validated",
            "validated_firmware",
            "active_validations",
            "is_approved",
            "device_count",
            "created_at",
            "updated_at",
        ]

    def get_active_validations(self, obj) -> int | None:
        return getattr(obj, "active_validations", None)

    def to_internal_value(self, data):
        # A read-only field is silently ignored by DRF; for this one silence
        # would let a client believe it had approved a band. Say so instead.
        if isinstance(data, dict):
            refused = [key for key in ("clinically_validated", "validated_firmware") if key in data]
            if refused:
                raise serializers.ValidationError(
                    {
                        key: (
                            "Set through POST /api/platform-admin/device-models/{id}/validations/ "
                            "with linked evidence, not directly."
                        )
                        for key in refused
                    },
                )
        return super().to_internal_value(data)

    def get_device_count(self, obj) -> int | None:
        # Only the platform view annotates it; a hospital never learns how
        # many bands other hospitals hold.
        return getattr(obj, "device_count", None)

    def validate_vitals_supported(self, value):
        return sorted(set(value))

    def validate(self, attrs):
        manufacturer = attrs.get("manufacturer", getattr(self.instance, "manufacturer", ""))
        model_name = attrs.get("model_name", getattr(self.instance, "model_name", ""))
        clash = DeviceModel.objects.filter(manufacturer__iexact=manufacturer, model_name__iexact=model_name)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError({"model_name": "This manufacturer and model are already listed."})
        return attrs


class DeviceModelBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeviceModel
        fields = [
            "id",
            "manufacturer",
            "model_name",
            "vitals_supported",
            "clinically_validated",
            "validated_firmware",
            "is_active",
        ]
        read_only_fields = fields


class DeviceSerializer(ValidatedFieldsMixin, serializers.ModelSerializer):
    field_rules = {"serial_number": "registration_number"}

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    acquisition_display = serializers.CharField(source="get_acquisition_display", read_only=True)
    wearer_name = serializers.CharField(
        source="assigned_pregnancy.patient.full_name",
        read_only=True,
        default="",
    )
    # Her patient record, for the portal's "Open patient" link: the patient page
    # is keyed by the Patient id, and ``assigned_pregnancy`` is the Pregnancy id
    # (the link used it and always landed on "not found"; local e2e, 17 Dec).
    wearer_patient_id = serializers.UUIDField(
        source="assigned_pregnancy.patient_id",
        read_only=True,
        default=None,
    )
    is_assigned = serializers.BooleanField(read_only=True)
    # Phase 5. ``model`` is writable on register/update (an active catalogue
    # entry); ``model_detail`` is what it points at.
    model = serializers.PrimaryKeyRelatedField(
        queryset=DeviceModel.objects.filter(is_active=True),
        required=False,
        allow_null=True,
    )
    model_detail = DeviceModelBriefSerializer(source="model", read_only=True)
    is_verified = serializers.BooleanField(read_only=True)
    is_paired = serializers.BooleanField(read_only=True)
    connection_status_display = serializers.CharField(source="get_connection_status_display", read_only=True)
    # Phase 10A: an NGO's band (lent to this hospital or worn by its patient).
    # The hospital cannot change its status; the NGO manages it.
    is_ngo_owned = serializers.BooleanField(read_only=True)
    # Phase 15: why its readings are flagged unverified (None = verified).
    unverified_reason = serializers.CharField(read_only=True, allow_null=True)

    def validate_notes(self, value):
        return check_text_length(value, REASON_MAX)

    class Meta:
        model = Device
        fields = [
            "id",
            "serial_number",
            "is_ngo_owned",
            "status",
            "status_display",
            "acquisition",
            "acquisition_display",
            "assigned_pregnancy",
            "wearer_name",
            "wearer_patient_id",
            "is_assigned",
            "assigned_at",
            "notes",
            "created_at",
            "model",
            "model_detail",
            "is_verified",
            "is_paired",
            "paired_at",
            "last_seen_at",
            "last_data_at",
            "battery_pct",
            "firmware",
            "hardware_version",
            "app_version",
            "versions_reported_at",
            "unverified_reason",
            "connection_status",
            "connection_status_display",
        ]
        read_only_fields = [
            "id",
            # A new band is in stock; its status changes only through the
            # status endpoint (which writes the DeviceEvent and never offers
            # "assigned"). Registering one as "assigned" left it unpairable.
            "status",
            "status_display",
            "acquisition_display",
            "assigned_pregnancy",
            "wearer_name",
            "wearer_patient_id",
            "is_assigned",
            "assigned_at",
            "created_at",
            "model_detail",
            "is_verified",
            "is_paired",
            "paired_at",
            "last_seen_at",
            "last_data_at",
            "battery_pct",
            "firmware",
            "hardware_version",
            "app_version",
            "versions_reported_at",
            "unverified_reason",
            "connection_status",
            "connection_status_display",
        ]


class DeviceUpdateSerializer(serializers.ModelSerializer):
    """What staff may edit on a registered band. Not the serial (the band's
    identity, which readings and pairing key on) and not the status (its own
    endpoint, which also takes the band off a wrist when needed)."""

    model = serializers.PrimaryKeyRelatedField(
        queryset=DeviceModel.objects.filter(is_active=True),
        required=False,
        allow_null=True,
    )

    def validate_notes(self, value):
        return check_text_length(value, REASON_MAX)

    class Meta:
        model = Device
        fields = ["model", "acquisition", "notes"]


class DeviceStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[
            (Device.STATUS_IN_STOCK, "In stock"),
            (Device.STATUS_RETURNED, "Returned"),
            (Device.STATUS_FAULTY, "Faulty"),
            (Device.STATUS_LOST, "Lost"),
        ],
    )
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")


class DeviceEventSerializer(serializers.ModelSerializer):
    event_type_display = serializers.CharField(source="get_event_type_display", read_only=True)
    actor_name = serializers.CharField(source="actor.get_full_name", read_only=True, default="")

    class Meta:
        model = DeviceEvent
        fields = [
            "id",
            "event_type",
            "event_type_display",
            "message",
            "detail",
            "actor_name",
            "created_at",
            "resolved_at",
        ]
        read_only_fields = fields


class DeviceNoticeSerializer(serializers.ModelSerializer):
    """A notice as her app shows it."""

    type = serializers.CharField(source="event_type", read_only=True)

    class Meta:
        model = DeviceEvent
        fields = ["id", "type", "message", "created_at"]
        read_only_fields = fields


class MyDeviceSerializer(serializers.ModelSerializer):
    """Her band as her app sees it: no hospital notes, no acquisition terms."""

    model_detail = DeviceModelBriefSerializer(source="model", read_only=True)
    unverified_device = serializers.SerializerMethodField()
    unverified_reason = serializers.CharField(read_only=True, allow_null=True)
    is_paired = serializers.BooleanField(read_only=True)

    class Meta:
        model = Device
        fields = [
            "id",
            "serial_number",
            "model_detail",
            "unverified_device",
            "is_paired",
            "paired_at",
            "assigned_at",
            "last_seen_at",
            "last_data_at",
            "battery_pct",
            "firmware",
            "hardware_version",
            "app_version",
            "versions_reported_at",
            "unverified_reason",
            "connection_status",
        ]
        read_only_fields = fields

    def get_unverified_device(self, obj) -> bool:
        return not obj.is_verified


class DeviceVersionsMixin(ValidatedFieldsMixin, serializers.Serializer):
    """Phase 15: what her app reports about the band and itself. All optional;
    a key that is sent is stored (history on change), one that is not is kept."""

    field_rules = {"firmware": "version", "hardware_version": "version", "app_version": "version"}

    firmware = serializers.CharField(max_length=64, required=False, allow_blank=True)
    hardware_version = serializers.CharField(max_length=64, required=False, allow_blank=True)
    app_version = serializers.CharField(max_length=64, required=False, allow_blank=True)

    def versions(self) -> dict:
        return {
            key: self.validated_data[key]
            for key in ("firmware", "hardware_version", "app_version")
            if key in self.validated_data
        }


class PairDeviceSerializer(DeviceVersionsMixin):
    serial_number = serializers.CharField(max_length=64, trim_whitespace=True)


class DeviceStatusPingSerializer(DeviceVersionsMixin):
    battery_pct = serializers.IntegerField(min_value=0, max_value=100)
    connected = serializers.BooleanField(required=False)


def _birth_times(serializer, obj) -> dict:
    """{pregnancy id: birth time or None} for every assessment the root
    serializer is rendering -- one query per response, not per row."""
    from django.db.models import QuerySet  # noqa: PLC0415

    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord  # noqa: PLC0415

    context = serializer.context
    times = context.get("_birth_times")
    if times is None or obj.pregnancy_id not in times:
        root = serializer.root.instance
        items = root if isinstance(root, list | tuple | QuerySet) else [obj]
        ids = {pk for item in items if (pk := getattr(item, "pregnancy_id", None)) is not None} | {obj.pregnancy_id}
        found = dict(BirthRecord.objects.filter(pregnancy_id__in=ids).values_list("pregnancy_id", "delivered_at"))
        times = {**(times or {}), **{pk: found.get(pk) for pk in ids}}
        context["_birth_times"] = times
    return times


def assessment_phase(serializer, obj) -> str:
    """Phase 18 (design X3): antenatal or postnatal at the reading's time. The
    engine scoring it is unchanged either way; this only says which it was."""
    from momcare_platform.core.common.obstetrics import episode_phase  # noqa: PLC0415

    moment = obj.reading.recorded_at if obj.reading_id and obj.reading is not None else obj.assessed_at
    return episode_phase(_birth_times(serializer, obj).get(obj.pregnancy_id), moment)


class _CurrentLabelsSerializer(serializers.ModelSerializer):
    """The vital labels by today's rules, not the ones stored on the scoring day."""

    def to_representation(self, instance):
        return {**super().to_representation(instance), **instance.current_categories()}


class RiskAssessmentSerializer(_CurrentLabelsSerializer):
    risk_level_display = serializers.CharField(source="get_risk_level_display", read_only=True)
    final_risk_level_display = serializers.CharField(source="get_final_risk_level_display", read_only=True)
    review_status_display = serializers.CharField(source="get_review_status_display", read_only=True)
    needs_review = serializers.BooleanField(read_only=True)
    verified_by_name = serializers.CharField(
        source="verified_by.get_full_name",
        read_only=True,
        default="",
    )
    # The vitals behind this judgement, inline — a caller reading an
    # assessment gets the reading with it, not just a reading_id it has to
    # look up separately.
    reading = VitalReadingSerializer(read_only=True)
    # Phase 18: antenatal / postnatal at the reading's time (read-only).
    phase = serializers.SerializerMethodField()

    class Meta:
        model = RiskAssessment
        fields = [
            "id",
            "risk_level",
            "risk_level_display",
            "final_risk_level",
            "final_risk_level_display",
            "previous_risk_level",
            "confirmed_risk_level",
            "review_status",
            "review_status_display",
            "flagged_for_review",
            "reading",
            "bp_category",
            "heart_rate_category",
            "temperature_category",
            "glucose_category",
            "hemoglobin_category",
            "confidence",
            "assessed_at",
            "needs_review",
            "verified_at",
            "verified_by_name",
            # Phase 3: model vs safety net vs final, and why.
            "model_level",
            "safety_net_level",
            "final_source",
            "safety_net_reasons",
            "safety_net_metrics",
            "completeness",
            "missing_metrics",
            "inputs_used",
            "bounds_snapshot",
            "level_changed",
            "phase",
        ]
        read_only_fields = fields

    def get_phase(self, obj) -> str:
        return assessment_phase(self, obj)


class PatientRiskAssessmentSerializer(_CurrentLabelsSerializer):
    """A risk assessment as its owner sees it: the level that was acted on, the category of each
    vital, when, and the reading behind it. Nothing of the staff review workflow -- the model's raw
    answer, its confidence, whether it was flagged, review status, who confirmed it."""

    final_risk_level_display = serializers.CharField(source="get_final_risk_level_display", read_only=True)
    reading = PatientVitalReadingSerializer(read_only=True)
    reason = serializers.SerializerMethodField()
    phase = serializers.SerializerMethodField()

    class Meta:
        model = RiskAssessment
        fields = [
            "id",
            "final_risk_level",
            "final_risk_level_display",
            "reason",
            "bp_category",
            "heart_rate_category",
            "temperature_category",
            "glucose_category",
            "hemoglobin_category",
            "assessed_at",
            "reading",
            "phase",
        ]
        read_only_fields = fields

    def get_reason(self, obj) -> str:
        return plain_reason(obj)

    def get_phase(self, obj) -> str:
        return assessment_phase(self, obj)


# Worded for her; raw rule data (thresholds, sources, bounds) stays staff-side.
_PLAIN_BAND = {"severe_low": "very low", "below_normal": "low", "above_normal": "high", "severe_high": "very high"}


def plain_reason(assessment: RiskAssessment) -> str:
    """One plain-language sentence for the patient app: what made this level.

    Built from the safety net's reasons (the worst first), e.g. "Your blood
    pressure is very high." When the model alone raised the level, a general
    sentence instead -- never a made-up specific value.
    """
    if assessment.final_risk_level == RiskAssessment.LEVEL_LOW:
        return "Your latest readings are within the expected range."
    reasons = sorted(
        assessment.safety_net_reasons or [],
        key=lambda r: 0 if r.get("level") == RiskAssessment.LEVEL_HIGH else 1,
    )
    phrases: list[str] = []
    seen_labels: set[str] = set()
    for reason in reasons:
        label = reason.get("plain_label") or "a reading"
        if label in seen_labels:
            continue  # systolic and diastolic are one "blood pressure"
        seen_labels.add(label)
        phrases.append(f"{label} is {_PLAIN_BAND.get(reason.get('band'), 'outside the expected range')}")
    if phrases:
        joined = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + " and " + phrases[-1]
        return f"Your {joined}."
    return "Your readings together need a closer look by your care team."


class DeviceAssignSerializer(serializers.Serializer):
    device_id = serializers.UUIDField()
    acquisition = serializers.ChoiceField(
        choices=Device.ACQUISITION_CHOICES,
        required=False,
        allow_blank=True,
        default="",
    )
