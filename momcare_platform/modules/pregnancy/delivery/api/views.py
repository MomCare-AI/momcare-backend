"""Birth, postnatal schedule and discharge endpoints (Phase 18, design C3).

Locked feature (``postnatal_care``): the episode itself, never switched off.

Web (hospital staff; scoped to the caller's hospital before every lookup, so
another hospital's pregnancy is a 404):

- ``GET  /api/pregnancies/{id}/birth-record/`` -- staff;
- ``PUT  /api/pregnancies/{id}/birth-record/`` -- clinicians: record the birth
  and its babies (201), or correct them within 72 hours (200);
- ``GET  /api/pregnancies/{id}/pnc-schedule/`` -- staff: the four WHO
  postnatal contacts and their status;
- ``POST /api/pregnancies/{id}/discharge/`` -- clinicians: end the episode
  (409 ``live_alerts`` while any alert is live).

Mobile (hers): ``GET /api/my-birth-record/`` -- the date, how her baby was
born, each baby's weight, her postnatal check-ups.
"""

from __future__ import annotations

from django.db.models import Prefetch
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.permissions import IsClinician
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.delivery import pnc_schedule, services
from momcare_platform.modules.pregnancy.delivery.api.serializers import (
    BirthRecordInputSerializer,
    DischargeSerializer,
    birth_record_payload,
    my_birth_payload,
    staff_pnc_contact,
)
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
)

NO_BIRTH = {"detail": "No birth has been recorded for this pregnancy.", "code": "no_birth_record"}


def _record_for(pregnancy, organization_id) -> BirthRecord | None:
    # The authors are prefetched from this hospital only (Phase 11 rule: after
    # a transfer the sender's staff are not named to the receiver).
    people = User.objects.filter(organization_id=organization_id).only("id", "first_name", "last_name", "email")
    return (
        BirthRecord.objects.filter(pregnancy=pregnancy, organization_id=organization_id)
        .prefetch_related(Prefetch("recorded_by", queryset=people), Prefetch("updated_by", queryset=people))
        .first()
    )


def _newborns(record: BirthRecord) -> list[Newborn]:
    return list(Newborn.objects.filter(birth_record=record).order_by("order"))


class DeliveryStaffView(StaffScopedView):
    organization_lookup = "pregnancy__patient__location__organization"


class BirthRecordView(DeliveryStaffView):
    def get_permissions(self):
        if self.request.method == "PUT":
            return [IsAuthenticated(), IsClinician()]
        return super().get_permissions()

    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        record = _record_for(pregnancy, request.user.organization_id)
        if record is None:
            return Response(NO_BIRTH, status=status.HTTP_404_NOT_FOUND)
        return Response(birth_record_payload(record, pregnancy, _newborns(record)))

    def put(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = BirthRecordInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        newborns = [dict(item) for item in data.pop("newborns")]
        for item in newborns:
            item.setdefault("order", 1)
        try:
            record, created = services.save_birth_record(pregnancy, data, newborns, by=request.user)
        except services.EpisodeError as exc:
            return Response(exc.body(), status=exc.status)
        record = _record_for(pregnancy, request.user.organization_id) or record
        return Response(
            birth_record_payload(record, pregnancy, _newborns(record)),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class PncScheduleView(DeliveryStaffView):
    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        record = services.birth_of(pregnancy)
        rows = services.pnc_rows(pregnancy, record, services.pnc_visits(pregnancy))
        nxt = pnc_schedule.next_contact(rows)
        return Response(
            {
                "pregnancy_id": str(pregnancy.pk),
                "pregnancy_status": pregnancy.status,
                "phase": pregnancy.phase,
                "delivered_at": record.delivered_at if record else None,
                "contacts": [staff_pnc_contact(row) for row in rows],
                "next_contact": (
                    {"number": nxt["number"], "label": nxt["label"], "status": nxt["status"], **nxt["window"]}
                    if nxt
                    else None
                ),
                "counts": pnc_schedule.counts(rows),
                "rule": pnc_schedule.RULE,
                "source": pnc_schedule.SOURCE,
                "clinical_review": "Not reviewed by an obstetrician.",
            }
        )


class DischargeView(DeliveryStaffView):
    permission_classes = [IsAuthenticated, IsClinician]

    def post(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = DischargeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        chosen = data.get("status")
        if chosen is None:
            if pregnancy.birth is None:
                return Response(
                    {"status": ["Say how the pregnancy ended (no birth is recorded)."], "code": "status_required"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Review batch 51: when every baby is recorded stillborn, the
            # episode ended as a stillbirth -- "delivered" lost it from her next
            # pregnancy's history (risk_factors suggests previous_stillbirth
            # from this status).
            chosen = services.default_ending(pregnancy)
        try:
            result = services.end_episode(
                pregnancy,
                status=chosen,
                reason=data["reason"],
                by=request.user,
                outcome_date=data.get("outcome_date"),
                note=data.get("follow_up") or "",
            )
        except services.EpisodeError as exc:
            return Response(exc.body(), status=exc.status)
        return Response(
            {
                "pregnancy_id": str(pregnancy.pk),
                "status": pregnancy.status,
                "outcome_date": pregnancy.outcome_date,
                "discharged_at": pregnancy.discharged_at,
                "discharge_reason": pregnancy.discharge_reason,
                "follow_up": pregnancy.discharge_note,
                "returned_devices": result["returned_devices"],
            }
        )


class MyBirthRecordView(HerView):
    """Her most recent birth at her hospital (also after her discharge)."""

    def get(self, request):
        if request.user.organization_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        record = (
            self.her_rows(BirthRecord.objects.all())
            .select_related("pregnancy", "pregnancy__patient")
            .order_by("-delivered_at")
            .first()
        )
        if record is None:
            return Response(NO_BIRTH, status=status.HTTP_404_NOT_FOUND)
        pregnancy = record.pregnancy
        rows = services.pnc_rows(pregnancy, record, services.pnc_visits(pregnancy))
        return Response(my_birth_payload(record, pregnancy, _newborns(record), rows))
