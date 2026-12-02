"""Data-bound endpoints (Phase 3, decision D6) and the safety-net reference.

Every lookup is scoped to the caller's hospital first, so another hospital's
location or patient is "not found" (404), never "forbidden".

Who edits (roadmap Phase 3, item 5):
- organisation bounds: hospital admin;
- location bounds: hospital admin, or that location's manager;
- patient bounds: any clinician (provider, nurse, care manager) or hospital admin.
Any hospital staff may read effective bounds and the history.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_model import safety_net
from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.permissions import IsClinician, IsHospitalAdmin, IsHospitalStaff, user_role_code
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.common.validators import validate_label
from momcare_platform.core.geo.api.views import MetaView
from momcare_platform.core.locations.models import Location
from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.vitals import bounds as bound_services
from momcare_platform.modules.pregnancy.vitals.models import DataBound, DataBoundChange

NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}


class BoundItemSerializer(serializers.Serializer):
    metric = serializers.ChoiceField(choices=list(safety_net.METRICS))
    # Both null resets the metric to the inherited (location / organisation /
    # platform) bound.
    normal_min = serializers.DecimalField(
        max_digits=6, decimal_places=2, required=False, allow_null=True, default=None
    )
    normal_max = serializers.DecimalField(
        max_digits=6, decimal_places=2, required=False, allow_null=True, default=None
    )


class BoundUpdateSerializer(serializers.Serializer):
    bounds = BoundItemSerializer(many=True, allow_empty=False, max_length=len(safety_net.METRICS))
    # Kept in the append-only history: "who widened her normal range, and why".
    reason = serializers.CharField(max_length=500, validators=[validate_label])


class EffectiveBoundSerializer(serializers.Serializer):
    metric = serializers.CharField()
    label = serializers.CharField()
    unit = serializers.CharField()
    normal_min = serializers.FloatField(allow_null=True)
    normal_max = serializers.FloatField(allow_null=True)
    severe_low = serializers.FloatField(allow_null=True)
    severe_high = serializers.FloatField(allow_null=True)
    severe_high_operator = serializers.CharField()
    platform_normal_min = serializers.FloatField(allow_null=True)
    platform_normal_max = serializers.FloatField(allow_null=True)
    source_level = serializers.CharField()
    is_custom = serializers.BooleanField()
    updated_at = serializers.DateTimeField(allow_null=True)
    updated_by_name = serializers.CharField()


class DataBoundChangeSerializer(serializers.ModelSerializer):
    changed_by_name = serializers.SerializerMethodField()
    location_name = serializers.CharField(source="location.name", read_only=True, default="")
    patient_name = serializers.CharField(source="patient.full_name", read_only=True, default="")

    class Meta:
        model = DataBoundChange
        fields = [
            "id",
            "level",
            "metric",
            "location",
            "location_name",
            "patient",
            "patient_name",
            "old_min",
            "old_max",
            "new_min",
            "new_max",
            "reason",
            "changed_by_name",
            "changed_at",
        ]
        read_only_fields = fields

    def get_changed_by_name(self, obj) -> str:
        changed_by = related_or_none(obj, "changed_by")
        return changed_by.get_full_name() if changed_by else ""


class BoundsView(OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def hospital_or_error(self, request):
        org = request.user.organization
        if org is None:
            return None, Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return org, None

    def location_or_404(self, location_id):
        try:
            return self.scope_to_organization(Location.objects.all()).get(pk=location_id), None
        except Location.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Location not found."}, status=status.HTTP_404_NOT_FOUND)

    def scoped(self, queryset, lookup: str):
        """``scope_to_organization`` along ``lookup`` -- these views reach three
        models (Location and DataBoundChange carry ``organization`` directly,
        Patient goes through ``location__organization``)."""
        previous, self.organization_lookup = self.organization_lookup, lookup
        try:
            return self.scope_to_organization(queryset)
        finally:
            self.organization_lookup = previous

    def patient_or_404(self, patient_id):
        try:
            patient = (
                self.scoped(Patient.objects.all(), "location__organization")
                .select_related("location")
                .get(pk=patient_id)
            )
        except Patient.DoesNotExist, DjangoValidationError, ValueError:
            return None, Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        return patient, None

    @staticmethod
    def _weeks_for(patient) -> int | None:
        pregnancy = patient.current_pregnancy if patient else None
        age = calculate_gestational_age(pregnancy.edd) if pregnancy else None
        return age.weeks if age else None

    def effective_response(self, org, *, location=None, patient=None):
        if patient is not None:
            location = patient.location
        effective = bound_services.effective_bounds(
            organization_id=org.id,
            location_id=location.id if location else None,
            patient_id=patient.id if patient else None,
            gestational_weeks=self._weeks_for(patient),
        )
        return {
            "organization": str(org.id),
            "location": str(location.id) if location else None,
            "patient": str(patient.id) if patient else None,
            "results": EffectiveBoundSerializer(list(effective.values()), many=True).data,
        }


class EffectiveBoundsView(BoundsView):
    """``GET /api/data-bounds/`` -- the effective normal range for every metric,
    for the hospital, a location (``?location=``) or a patient (``?patient=``,
    which also applies her location's bounds)."""

    def get(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        patient = location = None
        if request.query_params.get("patient"):
            patient, missing = self.patient_or_404(request.query_params["patient"])
            if missing:
                return missing
        elif request.query_params.get("location"):
            location, missing = self.location_or_404(request.query_params["location"])
            if missing:
                return missing
        return Response(self.effective_response(org, location=location, patient=patient))


class _UpdateBoundsMixin:
    def apply(self, request, org, *, location=None, patient=None):
        serializer = BoundUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changes = bound_services.update_bounds(
            organization=org,
            location=location,
            patient=patient,
            items=serializer.validated_data["bounds"],
            reason=serializer.validated_data["reason"],
            actor=request.user,
        )
        body = self.effective_response(org, location=location, patient=patient)  # type: ignore[attr-defined]
        body["changes"] = DataBoundChangeSerializer(changes, many=True).data
        return Response(body)


class OrganizationBoundsUpdateView(_UpdateBoundsMixin, BoundsView):
    """``PUT /api/data-bounds/organization/`` -- hospital admin only."""

    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def put(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        return self.apply(request, org)


class LocationBoundsUpdateView(_UpdateBoundsMixin, BoundsView):
    """``PUT /api/data-bounds/locations/<id>/`` -- hospital admin, or the
    manager of that very location."""

    def put(self, request, location_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        location, missing = self.location_or_404(location_id)
        if missing:
            return missing
        is_admin = user_role_code(request.user) in IsHospitalAdmin.allowed_roles
        if not is_admin and location.location_manager_id != request.user.id:
            return Response(
                {"detail": "Only a hospital admin or this location's manager can change its bounds."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return self.apply(request, org, location=location)


class PatientBoundsUpdateView(_UpdateBoundsMixin, BoundsView):
    """``PUT /api/data-bounds/patients/<id>/`` -- any clinician or hospital admin."""

    permission_classes = [IsAuthenticated, (IsClinician | IsHospitalAdmin)]

    def put(self, request, patient_id):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        patient, missing = self.patient_or_404(patient_id)
        if missing:
            return missing
        return self.apply(request, org, patient=patient)


class DataBoundHistoryView(BoundsView):
    """``GET /api/data-bounds/history/`` -- the append-only change history,
    newest first. ``?patient=`` / ``?location=`` narrow it to that level,
    ``?metric=`` / ``?level=`` further."""

    def get(self, request):
        org, error = self.hospital_or_error(request)
        if error:
            return error
        history = self.scope_to_organization(DataBoundChange.objects.all()).select_related(
            "changed_by",
            "location",
            "patient",
        )
        params = request.query_params
        if params.get("patient"):
            patient, missing = self.patient_or_404(params["patient"])
            if missing:
                return missing
            history = history.filter(patient=patient)
        elif params.get("location"):
            location, missing = self.location_or_404(params["location"])
            if missing:
                return missing
            history = history.filter(location=location)
        if params.get("metric") in safety_net.METRICS:
            history = history.filter(metric=params["metric"])
        if params.get("level") in dict(DataBound.LEVEL_CHOICES):
            history = history.filter(level=params["level"])

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(history.order_by("-changed_at", "id"), request, view=self)
        return paginator.get_paginated_response(DataBoundChangeSerializer(page, many=True).data)


class SafetyThresholdsView(MetaView):
    """``GET /api/meta/safety-thresholds/`` -- the platform guideline table with
    every source and its verification status. Public reference data like the
    rest of ``/api/meta/``: no tenant data, no PHI."""

    def get(self, request):
        return Response(safety_net.reference_table())
