"""Monitoring endpoints — readings and devices.

Everything here hangs off a pregnancy that is resolved through the caller's own
hospital, so a reading can never be filed against another tenant's patient.
"""

from collections.abc import Callable
from datetime import timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS
from momcare_platform.core.common.ordering import NEWEST_FIRST
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician, IsHospitalAdmin, IsHospitalStaff
from momcare_platform.core.common.scoping import (
    OrganizationScopedQuerysetMixin,
)
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.vitals.api.serializers import (
    DeviceAssignSerializer,
    DeviceSerializer,
    RiskAssessmentSerializer,
    VitalReadingCreateSerializer,
    VitalReadingSerializer,
)
from momcare_platform.modules.pregnancy.vitals.devices import hospital_devices
from momcare_platform.modules.pregnancy.vitals.models import Device, RiskAssessment
from momcare_platform.modules.pregnancy.vitals.services import (
    MonitoringError,
    assign_device,
    bulk_resolve_risk_reviews,
    compute_vitals_summary,
    current_risk,
    escalate_risk,
    latest_readings,
    readings_in_window,
    reassess_risk,
    record_manual_reading,
    review_risk,
    unassign_device,
)

NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}


class MonitoringView(OrganizationScopedQuerysetMixin, APIView):
    """Base for monitoring endpoints, scoped to the caller's hospital."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "patient__location__organization"

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def get_pregnancy_or_404(self, pregnancy_id):
        """Scope first, then look up, so another hospital's pregnancy resolves
        to nothing rather than being found and refused."""
        try:
            pregnancy = (
                self.scope_to_organization(Pregnancy.objects.all())
                .select_related("patient", "patient__location")
                .get(pk=pregnancy_id)
            )
        except Pregnancy.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response(
                {"detail": "Pregnancy not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return pregnancy, None


class ReadingListCreateView(MonitoringView):
    """A pregnancy's readings, and recording a new one."""

    def get(self, request, pregnancy_id):
        """``period``/``start_date``+``end_date`` narrow the window (a custom
        range wins if both are given); ``reading_type`` is what actually
        triggers the ``statistics`` block -- no separate flag, matching
        Neuro_RPM's own trigger. See
        docs/design/2026-09-25-reading-statistics-design.md.
        """
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        try:
            readings, statistics = readings_in_window(pregnancy, request.query_params)
        except serializers.ValidationError as exc:
            return Response(exc.detail, status=status.HTTP_400_BAD_REQUEST)

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(readings.order_by(*NEWEST_FIRST, "id"), request, view=self)
        body = paginator.get_paginated_response(VitalReadingSerializer(page, many=True).data)
        body.data["statistics"] = statistics
        return body

    def post(self, request, pregnancy_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        if not pregnancy.is_active:
            return Response(
                {"detail": "Readings can only be recorded against an active pregnancy."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = VitalReadingCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        recorded_at = serializer.validated_data.get("recorded_at")
        start = pregnancy.lmp or (pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if pregnancy.edd else None)
        if recorded_at is not None and start is not None and timezone.localdate(recorded_at) < start:
            # A reading years back was scored and could raise an alert, and its
            # Hb was carried forward as her standing value. Visits and lab
            # reports already refuse this.
            return Response(
                {"recorded_at": ["A reading cannot be from before this pregnancy began."], "code": "before_pregnancy"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # One path for every staff reading (Phase 16): the antenatal visit
        # records its vitals through the same function. Creating the reading
        # fires the post_save signal that scores it (vitals/signals.py) inside
        # this same transaction.
        reading, risk = record_manual_reading(pregnancy, serializer.validated_data, by=request.user)
        body = VitalReadingSerializer(reading).data
        body.update(risk)
        return Response(body, status=status.HTTP_201_CREATED)


class LatestReadingsView(MonitoringView):
    """The most recent reading event, for the patient header.

    None when there isn't one yet, rather than a fabricated normal-looking
    value — a screen that looks calm because data stopped arriving is the
    worst failure a monitoring system can have.
    """

    def get(self, request, pregnancy_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        latest = latest_readings(pregnancy)
        return Response(
            {
                "reading": VitalReadingSerializer(latest).data if latest else None,
                "total_count": pregnancy.readings.count(),
            },
        )


class VitalsSummaryView(MonitoringView):
    """Rolling 30-day average across every vital, no filters -- the quick
    glance-at-it card. See docs/design/2026-09-25-reading-statistics-design.md.
    """

    def get(self, request, pregnancy_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        return Response(compute_vitals_summary(pregnancy))


class RiskAssessmentView(MonitoringView):
    """A pregnancy's risk history — one row per reading, not just per
    transition (see ``reassess_risk()``'s own docstring for the reversal of
    the earlier "transitions only" design).

    ``current`` is always the true current assessment, whatever ``history``
    is filtered down to — clicking into a patient from either queue should
    still show what's actually going on right now, not just the filtered
    slice. ``history`` accepts ``review_status``/``actionable``/
    ``flagged_for_review`` query params, matching Neuro_RPM's own generic
    reading-list filters (``filterset_fields = ["patient", "reading_type",
    "is_out_of_range"]`` plus their own hand-rolled ``review_status``) —
    this is how their frontend gets "this patient's outstanding out-of-range
    readings" when a doctor clicks into a patient from their Reading Review
    workflow, and the equivalent call here is
    ``?review_status=pending&actionable=true`` (from the Risk Review Queue)
    or ``?review_status=pending&flagged_for_review=true`` (from the Low
    Confidence Queue).
    """

    def get(self, request, pregnancy_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        assessments = pregnancy.risk_assessments.select_related("verified_by", "reading")
        current = current_risk(pregnancy)

        history = assessments
        review_status = request.query_params.get("review_status")
        if review_status:
            history = history.filter(review_status=review_status)
        actionable = request.query_params.get("actionable")
        if actionable is not None:
            is_actionable = actionable.lower() in ("true", "1", "yes")
            history = (
                history.exclude(final_risk_level=RiskAssessment.LEVEL_LOW)
                if is_actionable
                else history.filter(final_risk_level=RiskAssessment.LEVEL_LOW)
            )
        flagged_for_review = request.query_params.get("flagged_for_review")
        if flagged_for_review is not None:
            history = history.filter(flagged_for_review=flagged_for_review.lower() in ("true", "1", "yes"))
        # Phase 3 (D17): the queue's own condition -- rows where the final level changed.
        level_changed = request.query_params.get("level_changed")
        if level_changed is not None:
            history = history.filter(level_changed=level_changed.lower() in ("true", "1", "yes"))

        return Response(
            {
                "current": RiskAssessmentSerializer(current).data if current else None,
                "history": RiskAssessmentSerializer(history[:50], many=True).data,
            },
        )

    def post(self, request, pregnancy_id):
        """Re-run scoring on demand — useful after correcting a reading."""
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        assessment = reassess_risk(pregnancy)
        if assessment is None:
            # reassess_risk() only declines to write now when there is no
            # reading to score at all, or the model itself refused (every
            # vital on the latest reading missing) -- not "unchanged level",
            # since every reading gets its own row.
            current = current_risk(pregnancy)
            return Response(
                {
                    "detail": "No reading available to score.",
                    "current": RiskAssessmentSerializer(current).data if current else None,
                },
            )
        return Response(RiskAssessmentSerializer(assessment).data, status=status.HTTP_201_CREATED)


class _RiskReviewActionView(MonitoringView):
    """Shared body for ``ReviewRiskView``/``EscalateRiskView`` — same lookup
    and ``confirmed_risk_level`` validation, differing only in which
    ``review_status`` the resolver lands on. Split into two endpoints (rather
    than one endpoint deriving the status) to match Neuro_RPM's own
    ``review()``/``escalate()`` action split exactly — the clinician picks
    which one applies, it isn't inferred from whether they agreed with the
    model.

    Clinicians (Provider/Nurse/Care Manager) or hospital_admin — matches
    Neuro_RPM's own permission for the identical action exactly:
    ``MANAGE = IsAdmin | IsCareManager`` on their reading review/escalate/
    bulk_review. Found via permission audit to be a real, unintentional
    divergence: this view originally reused the plain ``IsClinician`` class
    (excludes admin), whose reasoning was written for *Alert* acknowledgment
    specifically (an admin silencing the escalation ladder the moment it
    would reach them) — a concern that doesn't transfer to resolving a
    ``RiskAssessment``'s own ``review_status``, which never touches the
    Alert's escalation clock. Alert acknowledge/resolve (``modules/pregnancy/
    alerts/api/views.py``) keep plain ``IsClinician`` unchanged, since that
    reasoning is still valid there. This is additive relative to Neuro_RPM,
    not a narrowing to match them exactly — Provider/Nurse keep the access
    they already had; only hospital_admin's access was ever missing.
    """

    permission_classes = [IsAuthenticated, (IsClinician | IsHospitalAdmin)]
    resolver: Callable[..., RiskAssessment]

    def post(self, request, pregnancy_id, assessment_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        try:
            assessment = pregnancy.risk_assessments.get(pk=assessment_id)
        except RiskAssessment.DoesNotExist, DjangoValidationError, ValueError:
            return Response({"detail": "Assessment not found."}, status=status.HTTP_404_NOT_FOUND)

        confirmed = request.data.get("confirmed_risk_level")
        valid_levels = {choice[0] for choice in RiskAssessment.LEVEL_CHOICES}
        if not isinstance(confirmed, str) or confirmed not in valid_levels:  # [] in a set was a 500
            return Response(
                {"detail": f"confirmed_risk_level must be one of {sorted(valid_levels)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            assessment = self.resolver(assessment, confirmed_risk_level=confirmed, actor=request.user)
        except MonitoringError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(RiskAssessmentSerializer(assessment).data)


class ReviewRiskView(_RiskReviewActionView):
    """Mark a pending assessment as reviewed — no further action needed."""

    resolver = staticmethod(review_risk)


class EscalateRiskView(_RiskReviewActionView):
    """Mark a pending assessment as escalated — a triage label only. Matches
    Neuro_RPM's own ``escalate()`` exactly: no Alert side effect, no
    notification. MomCare's real escalation ladder (``Alert``/``AlertEvent``)
    already runs independently of this field — see ``escalate_risk()``'s
    docstring."""

    resolver = staticmethod(escalate_risk)


class RiskBulkReviewView(MonitoringView):
    """Review or escalate many pending assessments in one call — ported from
    Neuro_RPM's ``bulk-review`` action. Body: ``{"items": [{"assessment_id":
    <uuid>, "review_status": "reviewed" | "escalated", "confirmed_risk_level":
    "low" | "medium" | "high"}, ...]}``.

    Same permission as the single-assessment actions — see
    ``_RiskReviewActionView``'s own docstring for why hospital_admin is
    included here (matching Neuro_RPM's ``MANAGE``) but not on Alert
    acknowledge/resolve.
    """

    permission_classes = [IsAuthenticated, (IsClinician | IsHospitalAdmin)]
    organization_lookup = "pregnancy__patient__location__organization"

    def post(self, request):
        _, error = self.hospital_or_error(request)
        if error:
            return error

        raw_items = request.data.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            return Response({"detail": "'items' must be a non-empty list."}, status=status.HTTP_400_BAD_REQUEST)

        status_targets = {"reviewed": RiskAssessment.REVIEW_REVIEWED, "escalated": RiskAssessment.REVIEW_ESCALATED}
        valid_levels = {choice[0] for choice in RiskAssessment.LEVEL_CHOICES}
        parsed_items = []
        for index, entry in enumerate(raw_items):
            if not isinstance(entry, dict) or "assessment_id" not in entry or "review_status" not in entry:
                return Response(
                    {"detail": f"Item {index}: must be an object with 'assessment_id' and 'review_status'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            target = status_targets.get(str(entry.get("review_status")))
            if target is None:
                return Response(
                    {"detail": f"Item {index}: review_status must be one of {sorted(status_targets)}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            confirmed = entry.get("confirmed_risk_level")
            if not isinstance(confirmed, str) or confirmed not in valid_levels:
                return Response(
                    {"detail": f"Item {index}: confirmed_risk_level must be one of {sorted(valid_levels)}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            parsed_items.append((str(entry["assessment_id"]), target, confirmed))

        queryset = self.scope_to_organization(RiskAssessment.objects.all())
        try:
            updated = bulk_resolve_risk_reviews(parsed_items, actor=request.user, queryset=queryset)
        except MonitoringError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(RiskAssessmentSerializer(updated, many=True).data)


class DeviceListCreateView(MonitoringView):
    """The hospital's devices. Open to any hospital staff role, matching
    Neuro_RPM's own DeviceViewSet (IsAdmin | IsProvider | IsCareManager |
    IsNurse) -- confirmed during the 2026-09-26 permission audit."""

    organization_lookup = "organization"

    def get(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        # Its own bands, plus NGO bands lent to it or worn by its patients
        # (Phase 10A) -- the same clauses as the table's RLS policy.
        devices = (
            hospital_devices(Device.objects.all(), org.pk)
            .select_related("assigned_pregnancy__patient")
            .order_by("serial_number")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(devices, request, view=self)
        return paginator.get_paginated_response(DeviceSerializer(page, many=True).data)

    def post(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error

        serializer = DeviceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        device = Device.objects.create(organization=org, **serializer.validated_data)
        return Response(DeviceSerializer(device).data, status=status.HTTP_201_CREATED)


class DeviceAssignView(MonitoringView):
    """Put a band on a wrist, or take it off."""

    def post(self, request, pregnancy_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        serializer = DeviceAssignSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        device = (
            hospital_devices(Device.objects.all(), request.user.organization_id)
            .filter(pk=serializer.validated_data["device_id"])
            .first()
        )
        if device is None:
            return Response({"detail": "Device not found."}, status=status.HTTP_404_NOT_FOUND)
        # Locked before the "already assigned" check: two staff assigning one
        # band at once both passed it and the second silently took it from the
        # first woman (with her pairing).
        device = Device.objects.select_for_update().get(pk=device.pk)

        try:
            assign_device(
                device=device,
                pregnancy=pregnancy,
                acquisition=serializer.validated_data.get("acquisition", ""),
            )
        except MonitoringError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(DeviceSerializer(device).data)

    def delete(self, request, pregnancy_id):
        _, error = self.hospital_or_error(request)
        if error:
            return error
        pregnancy, missing = self.get_pregnancy_or_404(pregnancy_id)
        if missing:
            return missing

        device = pregnancy.devices.filter(status=Device.STATUS_ASSIGNED).first()
        if device is None:
            return Response(
                {"detail": "This patient is not wearing a device."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        unassign_device(device=device)
        return Response(DeviceSerializer(device).data)
