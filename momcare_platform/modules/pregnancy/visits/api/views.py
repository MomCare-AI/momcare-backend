"""Antenatal visit endpoints (Phase 16, design C2). Feature key ``antenatal_visits``.

Web (hospital staff; scoped to the caller's hospital before every lookup, so
another hospital's pregnancy or visit is a 404):

- ``GET  /api/pregnancies/{id}/visits/`` (``?kind=``) -- staff;
- ``POST /api/pregnancies/{id}/visits/`` -- clinicians (provider, nurse,
  care_manager); vitals become one staff reading through the reading path;
- ``GET|PATCH /api/visits/{id}/`` -- read: staff; correct: clinicians, 24 h;
- ``GET  /api/pregnancies/{id}/weight-gain/`` -- staff (IOM 2009).

Mobile (hers): ``GET /api/my-visits/`` -- when, where, weight, BP; no notes.
"""

from __future__ import annotations

from django.db.models import Prefetch
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
    as_uuid,
)
from momcare_platform.modules.pregnancy.visits import services, weight_gain
from momcare_platform.modules.pregnancy.visits.api.serializers import (
    VisitCreateSerializer,
    VisitUpdateSerializer,
    my_visit_payload,
    visit_payload,
)
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.api.serializers import VitalReadingCreateSerializer
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

VISIT_NOT_FOUND = {"detail": "Visit not found."}
FEATURE = "antenatal_visits"


def _readings_by_id(visits, organization_id) -> dict:
    """The linked readings of a page of visits, in one query, from the
    caller's own hospital (the reading table's own RLS agrees)."""
    ids = [v.reading_id for v in visits if v.reading_id]
    if not ids:
        return {}
    return {r.pk: r for r in VitalReading.objects.filter(pk__in=ids, organization_id=organization_id)}


def _with_people(queryset):
    # NOT NULL author: prefetched, never joined (Phase 11 rule -- after a
    # transfer the reading hospital may not see the sender's staff).
    people = User.objects.only("id", "first_name", "last_name", "email")
    # The visit's place too: after a transfer it is the sender's branch, which
    # the receiving hospital cannot read -- a join would drop the visit.
    return queryset.select_related("pregnancy").prefetch_related(
        "location", Prefetch("recorded_by", queryset=people), Prefetch("updated_by", queryset=people)
    )


def _error(exc: services.VisitError) -> Response:
    body: dict[str, object] = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


class VisitStaffView(FeatureGatedView, StaffScopedView):
    feature_key = FEATURE
    organization_lookup = "pregnancy__patient__location__organization"

    def visits(self):
        return self.scope_to_organization(ClinicalVisit.objects.all())


class PregnancyVisitListCreateView(VisitStaffView):
    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsClinician()]
        return super().get_permissions()

    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = self.visits().filter(pregnancy=pregnancy)
        kind = request.query_params.get("kind")
        if kind:
            if kind not in dict(ClinicalVisit.KIND_CHOICES):
                return Response({"kind": [f"Unknown kind {kind!r}."]}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(kind=kind)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(_with_people(queryset).order_by("-visited_at", "id"), request, view=self)
        readings = _readings_by_id(page, request.user.organization_id)
        return paginator.get_paginated_response(
            [visit_payload(visit, reading=readings.get(visit.reading_id)) for visit in page]
        )

    def post(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = VisitCreateSerializer(data=request.data, context={"pregnancy": pregnancy})
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        appointment = None
        if data.get("appointment"):
            # Scoped to her, at the caller's hospital, before it is looked at.
            appointment = Appointment.objects.filter(
                pk=data["appointment"], organization_id=request.user.organization_id, patient_id=pregnancy.patient_id
            ).first()
            if appointment is None:
                return Response(
                    {"appointment": ["No such appointment of hers."], "code": "appointment_not_found"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        data["appointment"] = appointment

        vitals = None
        raw_vitals = data.pop("vitals", None) or {}
        data.pop("checklist", None)
        data.pop("kind", None)
        if raw_vitals:
            # The reading endpoint's own validation, unchanged (one home).
            reading_input = VitalReadingCreateSerializer(data={**raw_vitals, "source": VitalReading.SOURCE_MANUAL})
            if not reading_input.is_valid():
                return Response({"vitals": reading_input.errors}, status=status.HTTP_400_BAD_REQUEST)
            vitals = {k: v for k, v in reading_input.validated_data.items() if k not in ("source", "recorded_at")}

        try:
            visit, risk = services.record_visit(pregnancy, data, vitals=vitals, by=request.user)
        except services.VisitError as exc:
            return _error(exc)
        visit = _with_people(ClinicalVisit.objects.filter(pk=visit.pk)).get()
        reading = VitalReading.objects.filter(pk=visit.reading_id).first() if visit.reading_id else None
        return Response(visit_payload(visit, reading=reading, risk=risk), status=status.HTTP_201_CREATED)


class VisitDetailView(VisitStaffView):
    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsAuthenticated(), IsClinician()]
        return super().get_permissions()

    def _visit(self, visit_id):
        pk = as_uuid(visit_id)
        if pk is None:
            return None
        return _with_people(self.visits().filter(pk=pk)).first()

    def get(self, request, visit_id):
        visit = self._visit(visit_id)
        if visit is None:
            return Response(VISIT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        readings = _readings_by_id([visit], request.user.organization_id)
        return Response(visit_payload(visit, reading=readings.get(visit.reading_id)))

    def patch(self, request, visit_id):
        visit = self._visit(visit_id)
        if visit is None:
            return Response(VISIT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = VisitUpdateSerializer(
            data=request.data, context={"instance": visit, "pregnancy": visit.pregnancy}
        )
        serializer.is_valid(raise_exception=True)
        try:
            services.update_visit(visit, dict(serializer.validated_data), by=request.user)
        except services.VisitError as exc:
            return _error(exc)
        visit = self._visit(visit.pk)
        readings = _readings_by_id([visit], request.user.organization_id)
        return Response(visit_payload(visit, reading=readings.get(visit.reading_id)))


class WeightGainView(VisitStaffView):
    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        visits = list(self.visits().filter(pregnancy=pregnancy, weight_kg__isnull=False).order_by("visited_at", "id"))
        return Response(weight_gain.weight_gain(pregnancy, visits))


class MyVisitListView(FeatureGatedView, HerView):
    """Her own visits at her hospital, newest first (every pregnancy there)."""

    feature_key = FEATURE

    def get(self, request):
        if request.user.organization_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        queryset = (
            self.her_rows(ClinicalVisit.objects.all()).prefetch_related("location").order_by("-visited_at", "id")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        readings = _readings_by_id(page, request.user.organization_id)
        return paginator.get_paginated_response(
            [my_visit_payload(visit, reading=readings.get(visit.reading_id)) for visit in page]
        )
