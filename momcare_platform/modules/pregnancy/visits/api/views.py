"""Antenatal visit endpoints (Phase 16, design C2). Feature key ``antenatal_visits``.

Web (hospital staff; scoped to the caller's hospital before every lookup, so
another hospital's pregnancy or visit is a 404):

- ``GET  /api/pregnancies/{id}/visits/`` (``?kind=``) -- staff;
- ``POST /api/pregnancies/{id}/visits/`` -- clinicians (provider, nurse,
  care_manager); vitals become one staff reading through the reading path;
- ``GET|PATCH /api/visits/{id}/`` -- read: staff; correct: clinicians, 24 h;
- ``GET  /api/pregnancies/{id}/weight-gain/`` -- staff (IOM 2009).

- ``GET  /api/pregnancies/{id}/anc-schedule/`` -- staff (Phase 17: the WHO
  eight-contact schedule and its checklist).

Mobile (hers): ``GET /api/my-visits/`` -- when, where, weight, BP; no notes;
``GET /api/my-anc-schedule/`` (Phase 17) -- her check-up plan in plain words.
"""

from __future__ import annotations

from django.db.models import Prefetch
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureGatedView, require_feature
from momcare_platform.core.common.obstetrics import calculate_gestational_age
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
    local_today,
)
from momcare_platform.modules.pregnancy.visits import schedule, services, weight_gain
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


def _with_people(queryset, organization_id):
    # NOT NULL author: prefetched, never joined (Phase 11 rule -- after a
    # transfer the reading hospital may not see the sender's staff). Filtered
    # to this hospital in the query too, not left to the users table's RLS.
    people = User.objects.filter(organization_id=organization_id).only("id", "first_name", "last_name", "email")
    # The visit's place too: after a transfer it is the sender's branch, which
    # the receiving hospital cannot read -- a join would drop the visit.
    # Phase 18: the birth record rides along (a postnatal visit's hours after
    # the birth; the pregnancy's phase) -- one join, not a query per row.
    return queryset.select_related("pregnancy", "pregnancy__birth_record").prefetch_related(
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


def _asks_for_postnatal(request) -> bool:
    if request.method == "GET":
        return request.query_params.get("kind") == ClinicalVisit.KIND_PNC
    data = request.data if hasattr(request.data, "get") else {}
    return data.get("kind") == ClinicalVisit.KIND_PNC


class KindGatedVisitView(VisitStaffView):
    """Phase 18: a postnatal visit belongs to the locked ``postnatal_care``
    feature (the episode itself), so switching the antenatal visit form off
    never stops a postnatal contact being recorded or read. Antenatal visits
    keep the ``antenatal_visits`` gate."""

    def initial(self, request, *args, **kwargs):
        if _asks_for_postnatal(request):
            self.feature_key = ""
        super().initial(request, *args, **kwargs)


class PregnancyVisitListCreateView(KindGatedVisitView):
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
        page = paginator.paginate_queryset(
            _with_people(queryset, request.user.organization_id).order_by("-visited_at", "id"), request, view=self
        )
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
        visit = _with_people(ClinicalVisit.objects.filter(pk=visit.pk), request.user.organization_id).get()
        reading = VitalReading.objects.filter(pk=visit.reading_id).first() if visit.reading_id else None
        return Response(visit_payload(visit, reading=reading, risk=risk), status=status.HTTP_201_CREATED)


class VisitDetailView(VisitStaffView):
    # Gated by the visit's own kind, after the scoped lookup (Phase 18).
    feature_key = ""

    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsAuthenticated(), IsClinician()]
        return super().get_permissions()

    def _visit(self, visit_id):
        pk = as_uuid(visit_id)
        if pk is None:
            return None
        visit = _with_people(self.visits().filter(pk=pk), self.request.user.organization_id).first()
        if visit is not None and visit.kind == ClinicalVisit.KIND_ANC:
            require_feature(FEATURE, self.request.user.organization_id)
        return visit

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
        # Only antenatal weights sit on the IOM gain band: a postnatal weight is not gestational gain.
        visits = list(
            self.visits()
            .filter(pregnancy=pregnancy, kind=ClinicalVisit.KIND_ANC, weight_kg__isnull=False)
            .order_by("visited_at", "id")
        )
        return Response(weight_gain.weight_gain(pregnancy, visits))


class MyVisitListView(FeatureGatedView, HerView):
    """Her own visits at her hospital, newest first (every pregnancy there).

    ``?kind=anc|pnc`` narrows the list. Like the staff list, ``?kind=pnc`` is not
    behind ``antenatal_visits``: postnatal visits belong to the locked
    ``postnatal_care`` (Phase 18), so switching the antenatal form off never hides
    them from her."""

    feature_key = FEATURE

    def initial(self, request, *args, **kwargs):
        if _asks_for_postnatal(request):
            self.feature_key = ""
        super().initial(request, *args, **kwargs)

    def get(self, request):
        if request.user.organization_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        queryset = self.her_rows(ClinicalVisit.objects.all())
        kind = request.query_params.get("kind")
        if kind:
            if kind not in (ClinicalVisit.KIND_ANC, ClinicalVisit.KIND_PNC):
                return Response({"kind": ["Choose anc or pnc."]}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(kind=kind)
        queryset = queryset.prefetch_related("location").order_by("-visited_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        readings = _readings_by_id(page, request.user.organization_id)
        return paginator.get_paginated_response(
            [my_visit_payload(visit, reading=readings.get(visit.reading_id)) for visit in page]
        )


# ── The WHO contact schedule (Phase 17, design C1) ───────────────────────────


def _gestational_age(edd, today) -> dict:
    age = calculate_gestational_age(edd, today) if edd else None
    return {"weeks": age.weeks, "days": age.days, "display": str(age)} if age else {"weeks": None, "days": None}


class AncScheduleView(VisitStaffView):
    """``GET /api/pregnancies/{id}/anc-schedule/``: the eight WHO contacts with
    their status, window dates, the visits holding each, BP/weight measured at
    them and the per-contact checklist (hospital staff)."""

    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        today = local_today(pregnancy)  # the same day her app's schedule uses
        visits = services.anc_visits(pregnancy)
        readings = _readings_by_id(visits, request.user.organization_id)
        rows = services.contact_rows(pregnancy, visits, today=today, readings_by_id=readings)
        nxt = schedule.next_contact(rows)
        return Response(
            {
                "pregnancy_id": str(pregnancy.pk),
                "pregnancy_status": pregnancy.status,
                "edd": pregnancy.edd,
                "as_of": today,
                # Frozen at the birth (Phase 18): the EDD keeps counting after it.
                "gestational_age": _gestational_age(pregnancy.edd, pregnancy.delivered_on or today),
                "booked_on": services.booked_on(pregnancy, visits),
                **schedule.staff_schedule(rows),
                "next_contact": (
                    {key: nxt[key] for key in ("number", "target_week", "target_date", "status")} if nxt else None
                ),
                "counts": schedule.counts(rows),
                "rule": schedule.RULE,
                "sources": schedule.SOURCES,
                "clinical_review": "Not reviewed by an obstetrician.",
            }
        )


class MyAncScheduleView(FeatureGatedView, HerView):
    """``GET /api/my-anc-schedule/``: her own check-up plan -- each contact's
    target week and date, its state in plain words (English and Urdu) and the
    next one. No checklist, no clinician detail."""

    feature_key = FEATURE

    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        today = local_today(pregnancy)
        rows = services.contact_rows(pregnancy, services.anc_visits(pregnancy), today=today)
        return Response(
            {
                "edd": pregnancy.edd,
                # Frozen at the birth (Phase 18): the EDD keeps counting after it.
                "gestational_age": _gestational_age(pregnancy.edd, pregnancy.delivered_on or today),
                "contacts": [schedule.her_contact(row) for row in rows],
                "next_contact": schedule.her_next_contact(rows),
                "note": "Eight check-ups, following the World Health Organization's plan for pregnancy care.",
            }
        )
