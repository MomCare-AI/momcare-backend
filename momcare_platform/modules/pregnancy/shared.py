"""Small bases shared by the Phase 8 clinical-workflow apps (symptoms,
adherence, appointments, guidance, home).

Two kinds of caller, two bases, one rule each:

- ``StaffScopedView``: hospital staff. Every queryset is scoped to the caller's
  hospital (mixin + RLS from the token) *before* any lookup, so another
  hospital's row is a 404, never a 403.
- ``HerView``: the patient app. Scoped to her hospital (her token carries it once
  she is enrolled) and then to her own record through ``patient__user``, so
  another woman's row -- even at the same hospital -- is "not found". Anything
  that monitors her needs her hospital pregnancy first (D18); before
  enrolment these answer 403 ``enrolment_required``.
"""

from __future__ import annotations

import uuid
from datetime import date

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.permissions import IsHospitalStaff, IsPatient
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.modules.pregnancy.vitals.devices import active_pregnancy_for

ENROLMENT_REQUIRED = {
    "detail": "Your hospital needs to enrol your pregnancy before you can use this.",
    "code": "enrolment_required",
}
PREGNANCY_NOT_FOUND = {"detail": "Pregnancy not found."}
PATIENT_NOT_FOUND = {"detail": "Patient not found."}


def as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None


def parse_day(value, *, field: str) -> tuple[date | None, Response | None]:
    """``YYYY-MM-DD`` from a query parameter; a clear 400 rather than a 500."""
    if not value:
        return None, None
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None, Response({field: ["Enter a date as YYYY-MM-DD."]}, status=status.HTTP_400_BAD_REQUEST)
    if not 1900 <= day.year <= 2100:
        # 0001-01-01 or 9999-12-31 overflowed in the day loops and the UTC
        # bounds built from it (500).
        return None, Response({field: ["Use a date between 1900 and 2100."]}, status=status.HTTP_400_BAD_REQUEST)
    return day, None


def local_today(pregnancy: Pregnancy) -> date:
    """Her calendar day, in her location's zone: a dose "for today" or an
    exercise "done today" means her today, not the server's."""
    from django.utils import timezone  # noqa: PLC0415

    return timezone.localtime(timezone.now(), resolve_location_tz(pregnancy.patient.location)).date()


class StaffScopedView(OrganizationScopedQuerysetMixin, APIView):
    """Hospital staff; set ``organization_lookup`` to the model's own path."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"

    def scoped_pregnancy(self, pregnancy_id) -> Pregnancy | None:
        pk = as_uuid(pregnancy_id)
        org_id = self.request.user.organization_id
        if pk is None or org_id is None:
            return None
        return (
            Pregnancy.objects.filter(pk=pk, patient__location__organization_id=org_id)
            .select_related("patient", "patient__location", "patient__organization")
            .first()
        )

    def scoped_patient(self, patient_id) -> Patient | None:
        pk = as_uuid(patient_id)
        org_id = self.request.user.organization_id
        if pk is None or org_id is None:
            return None
        return Patient.objects.filter(pk=pk, location__organization_id=org_id).select_related("location").first()


class HerView(OrganizationScopedQuerysetMixin, APIView):
    """The patient app; every query filters on her own account as well."""

    permission_classes = [IsAuthenticated, IsPatient]
    organization_lookup = "patient__location__organization"

    def her_pregnancy(self) -> Pregnancy | None:
        """Her active pregnancy at her hospital, or None before enrolment."""
        org_id = self.request.user.organization_id
        if org_id is None:
            return None
        return active_pregnancy_for(
            self.request.user, queryset=Pregnancy.objects.filter(patient__location__organization_id=org_id)
        )

    def her_rows(self, queryset, *, lookup: str = "organization"):
        """``queryset`` scoped to her hospital (by ``lookup``) and to herself."""
        org_id = self.request.user.organization_id
        if org_id is None:
            return queryset.none()
        return queryset.filter(**{lookup: org_id, "patient__user": self.request.user})
