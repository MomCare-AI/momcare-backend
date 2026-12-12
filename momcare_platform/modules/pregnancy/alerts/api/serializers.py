from rest_framework import serializers

from momcare_platform.core.notifications.models import EmailOutbox
from momcare_platform.modules.pregnancy.alerts import escalation
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent


class AlertEventSerializer(serializers.ModelSerializer):
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    actor_name = serializers.CharField(source="actor.get_full_name", read_only=True, default="")
    tier_label = serializers.SerializerMethodField()

    class Meta:
        model = AlertEvent
        # ``reading``/``rule``: the reading and the rule behind a raise, worsen
        # or recovery (Phase 3) -- empty for events the ladder itself wrote.
        fields = [
            "id",
            "kind",
            "kind_display",
            "tier",
            "tier_label",
            "detail",
            "reading",
            "rule",
            "actor_name",
            "created_at",
        ]
        read_only_fields = fields

    def get_tier_label(self, obj) -> str:
        return escalation.tier_label(obj.tier) if obj.tier else ""


class AlertSerializer(serializers.ModelSerializer):
    """One row of the alert list.

    Carries the patient inline. The alert list is read under time pressure and
    an extra request per row to find out *who* would make it useless.
    """

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    source_display = serializers.CharField(source="get_source_display", read_only=True)
    resolution_display = serializers.CharField(source="get_resolution_display", read_only=True)
    tier_label = serializers.CharField(read_only=True)
    next_escalation_at = serializers.DateTimeField(read_only=True)
    reasons = serializers.ListField(read_only=True)

    patient_id = serializers.UUIDField(source="pregnancy.patient.id", read_only=True)
    pregnancy_id = serializers.UUIDField(source="pregnancy.id", read_only=True)
    patient_name = serializers.CharField(source="pregnancy.patient.full_name", read_only=True)
    mrn = serializers.CharField(source="pregnancy.patient.mrn", read_only=True, default="")
    gestational_age = serializers.CharField(
        source="pregnancy.gestational_age_display",
        read_only=True,
        default="",
    )
    provider_name = serializers.SerializerMethodField()
    acknowledged_by_name = serializers.CharField(
        source="acknowledged_by.get_full_name",
        read_only=True,
        default="",
    )
    # Phase 10B: a live High alert at the top of the ladder *suggests*
    # "Request Ambulance for Patient". Only a suggestion: a person decides.
    ambulance_suggested = serializers.SerializerMethodField()

    class Meta:
        model = Alert
        fields = [
            "id",
            "source",
            "source_display",
            "level",
            "raised_during_watch",
            "last_trigger_recorded_at",
            "status",
            "status_display",
            "tier",
            "tier_label",
            "reasons",
            "raised_at",
            "ladder_started_at",
            "next_escalation_at",
            "last_escalated_at",
            "acknowledged_at",
            "acknowledged_by_name",
            "resolved_at",
            "resolution",
            "resolution_display",
            "patient_id",
            "pregnancy_id",
            "patient_name",
            "mrn",
            "gestational_age",
            "provider_name",
            "ambulance_suggested",
        ]
        read_only_fields = fields

    def get_ambulance_suggested(self, obj) -> bool:
        from momcare_platform.modules.pregnancy.emergencies.services import ambulance_suggested  # noqa: PLC0415

        return ambulance_suggested(obj)

    def get_provider_name(self, obj) -> str:
        """Empty when nobody is responsible — which the interface must show.

        A soft-deleted clinician still leaves the foreign key populated, so an
        inactive one is reported as no clinician rather than as cover.
        """
        staff = obj.pregnancy.provider
        if staff and staff.is_active and staff.user:
            return staff.user.get_full_name()
        return ""


class EmailDeliverySerializer(serializers.ModelSerializer):
    """One outbox row for this alert (Phase 7, P1): who was (or was not)
    emailed and why. Never the body or the link; the address only for staff
    (a family contact's is on her record, for those who may see it)."""

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    family_confirmed_present_at = serializers.DateTimeField(source="presence_confirmed_at", read_only=True)

    class Meta:
        model = EmailOutbox
        fields = [
            "id",
            "audience",
            "recipient_label",
            "reason",
            "critical",
            "status",
            "status_display",
            "detail",
            "redirected_to_test_inbox",
            "created_at",
            "sent_at",
            "family_confirmed_present_at",
        ]
        read_only_fields = fields

    redirected_to_test_inbox = serializers.SerializerMethodField()

    def get_redirected_to_test_inbox(self, obj) -> bool:
        return bool(obj.delivered_to) and obj.delivered_to.lower() != (obj.to_email or "").lower()


class AlertDetailSerializer(AlertSerializer):
    """The alert plus its full history — who was told, when, and who answered —
    and every email decision about it (``email_deliveries``, Phase 7)."""

    events = AlertEventSerializer(many=True, read_only=True)
    email_deliveries = serializers.SerializerMethodField()

    class Meta(AlertSerializer.Meta):
        fields = [*AlertSerializer.Meta.fields, "events", "email_deliveries"]
        read_only_fields = fields

    def get_email_deliveries(self, obj) -> list[dict]:
        # Same hospital as the alert, which the caller already reached through
        # tenant scoping; the outbox's own RLS agrees.
        rows = EmailOutbox.objects.filter(target_kind="alert", target_id=obj.id).order_by("created_at")
        return EmailDeliverySerializer(rows, many=True).data


class MyAlertSerializer(serializers.ModelSerializer):
    """Her own alert history (MC-012): when, why in plain words, and where it
    stands. Never the tier, who was told, staff names, the rule or the
    model's numbers."""

    reasons = serializers.SerializerMethodField()
    status_text = serializers.SerializerMethodField()

    class Meta:
        model = Alert
        fields = ["id", "raised_at", "level", "status", "status_text", "reasons", "resolved_at"]
        read_only_fields = fields

    def get_reasons(self, obj) -> list[str]:
        from momcare_platform.modules.pregnancy.alerts.notifications import plain_reasons_for_her  # noqa: PLC0415

        return plain_reasons_for_her(obj)

    def get_status_text(self, obj) -> str:
        return {
            Alert.STATUS_OPEN: "Your care team has been alerted.",
            Alert.STATUS_ACKNOWLEDGED: "Your care team is looking into it.",
            Alert.STATUS_RESOLVED: "Closed.",
        }.get(obj.status, "")


class ResolveSerializer(serializers.Serializer):
    # A clinician closes as handled or recovered only: ``pregnancy_ended`` is
    # never chosen by hand (an episode ends through ``end_episode``, which
    # refuses while an alert is live).
    resolution = serializers.ChoiceField(
        choices=[c for c in Alert.RESOLUTION_CHOICES if c[0] != Alert.RESOLUTION_PREGNANCY_ENDED],
        default=Alert.RESOLUTION_HANDLED,
    )
