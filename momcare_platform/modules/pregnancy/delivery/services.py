"""The birth, the postnatal contacts and the end of the episode (Phase 18, design C3, X1).

- ``save_birth_record``: create or correct (72 hours) her birth record and its
  newborns, in one transaction. The record is what turns the episode
  postnatal; nothing else changes on the pregnancy (it stays ``active``).
- ``end_episode``: **the one way an episode ends** -- used by
  ``POST /api/pregnancies/{id}/discharge/`` and by the old status PATCH on the
  pregnancy (core reaches it through ``importlib``). Refuses while any alert is
  live (a clinician resolves them first, so nothing is closed silently);
  stamps the discharge; returns a hospital band through the existing unassign
  service (an NGO band lent to her stays, and the NGO's ``return_due`` task
  appears from its loan as before). Reminders and schedules stop by
  themselves (derived from the status). ``Alert.RESOLUTION_PREGNANCY_ENDED``
  stays unused: no alert is ever closed by the end of an episode.
- The postnatal schedule from her visits, and the care activity
  ``postnatal_contact_due`` as SQL (a test checks the two agree).
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS
from momcare_platform.core.common.people import written_elsewhere
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.delivery import catalogue, pnc_schedule
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.shared import local_today

NEWBORN_FIELDS = (
    "outcome",
    "sex",
    "birth_weight_g",
    "apgar_1",
    "apgar_5",
    "resuscitated",
    "breastfed_within_1h",
    "birth_doses",
    "notes",
)
BIRTH_FIELDS = (
    "delivered_at",
    "place",
    "facility_name",
    "mode",
    "estimated_blood_loss_ml",
    "complications",
    "complications_other",
    "attended_by",
    "notes",
)
# With a birth on record, the episode can only end as one of these.
BIRTH_STATUSES = (Pregnancy.STATUS_DELIVERED, Pregnancy.STATUS_STILLBIRTH)


class EpisodeError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None, extra=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field
        self.extra = extra or {}

    def body(self) -> dict:
        body: dict = {"detail": str(self), "code": self.code, **self.extra}
        if self.field:
            body[self.field] = [str(self)]
        return body


def birth_of(pregnancy) -> BirthRecord | None:
    return BirthRecord.objects.filter(pregnancy=pregnancy).first()


# ── The birth record ─────────────────────────────────────────────────────────


def _pregnancy_start(pregnancy):
    return pregnancy.lmp or (pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if pregnancy.edd else None)


@transaction.atomic
def save_birth_record(pregnancy, data: dict, newborns: list[dict], *, by) -> tuple[BirthRecord, bool]:
    """Create (or, within 72 hours, correct) the birth record and its babies.

    ``newborns`` are matched by ``order``: an existing baby is corrected, a new
    order is added, and leaving one out is refused -- a newborn is never
    deleted. Returns (record, created)."""
    # Locked and re-read: a discharge committing while this request ran left a
    # birth record on an episode it had just ended as a miscarriage.
    pregnancy.status = (
        Pregnancy.objects.select_for_update(of=("self",)).values_list("status", flat=True).get(pk=pregnancy.pk)
    )
    if not pregnancy.is_active:
        raise EpisodeError(
            "A birth can only be recorded on an active pregnancy episode.", code="pregnancy_not_active", status=409
        )
    delivered_at = data["delivered_at"]
    start = _pregnancy_start(pregnancy)
    if (
        start is not None
        and timezone.localtime(delivered_at, resolve_location_tz(pregnancy.patient.location)).date() < start
    ):
        raise EpisodeError(
            "The birth cannot be before this pregnancy began.", code="before_pregnancy", field="delivered_at"
        )
    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    if ClinicalVisit.objects.filter(
        pregnancy=pregnancy, kind=ClinicalVisit.KIND_ANC, visited_at__gte=delivered_at
    ).exists():
        # An antenatal visit after the birth is refused when the visit is
        # recorded; dating the birth before one already recorded did the same.
        raise EpisodeError(
            "An antenatal visit is already recorded at or after that time.",
            code="after_antenatal_visit",
            field="delivered_at",
        )
    existing = BirthRecord.objects.select_for_update().filter(pregnancy=pregnancy).first()
    created = existing is None
    patient = pregnancy.patient
    record = existing or BirthRecord(
        organization_id=patient.organization_id, patient=patient, pregnancy=pregnancy, recorded_by=by
    )
    if not created and not record.is_editable:
        raise EpisodeError(
            "A birth record can be corrected for 72 hours after it was saved; this one is now read-only.",
            code="birth_record_locked",
            status=409,
        )
    if not created and written_elsewhere(record.recorded_by_id, record.organization_id):
        # Recorded at the hospital she was transferred from (the 72 h window
        # can span a transfer): not this hospital's entry to rewrite.
        raise EpisodeError(
            "This birth was recorded at another hospital before her transfer; it cannot be corrected here.",
            code="recorded_elsewhere",
            status=409,
        )
    elif not created:
        # Postnatal visits already placed against the birth time stay where
        # they are; moving the birth after one of them would put a postnatal
        # visit before the birth.
        first_pnc = (
            ClinicalVisit.objects.filter(pregnancy=pregnancy, kind=ClinicalVisit.KIND_PNC)
            .order_by("visited_at")
            .values_list("visited_at", flat=True)
            .first()
        )
        if first_pnc is not None and delivered_at > first_pnc:
            raise EpisodeError(
                "A postnatal visit is already recorded before that time.",
                code="after_postnatal_visit",
                field="delivered_at",
            )
        record.updated_by = by
    for field in BIRTH_FIELDS:
        if field in data:
            setattr(record, field, data[field])
    record.save()

    by_order = {n.order: n for n in Newborn.objects.select_for_update().filter(birth_record=record)}
    sent = {item["order"] for item in newborns}
    dropped = sorted(set(by_order) - sent)
    if dropped:
        raise EpisodeError(
            f"A recorded baby cannot be removed (order {', '.join(map(str, dropped))}); correct it instead.",
            code="newborn_removed",
            field="newborns",
        )
    for item in newborns:
        baby = by_order.get(item["order"]) or Newborn(
            organization_id=record.organization_id, pregnancy=pregnancy, birth_record=record, order=item["order"]
        )
        for field in NEWBORN_FIELDS:
            if field in item:
                setattr(baby, field, item[field])
        if not baby.born_alive:
            # Feeding and birth doses belong to a baby born alive.
            baby.breastfed_within_1h = ""
            baby.birth_doses = {}
        baby.save()
    if created:
        # The caller's pregnancy may have cached "no birth" when it read its
        # phase earlier in this request; it is postnatal from now on.
        pregnancy.birth_record = record
    return record, created


# ── Ending the episode ───────────────────────────────────────────────────────


def _return_hospital_bands(pregnancy, *, by) -> list[dict]:
    """A band of her hospital's (owned, or lent to it by an NGO) goes back on
    its shelf through the existing unassign service; an NGO band lent to *her*
    stays with her, and the NGO's loan (and its ``return_due`` task) carries on
    as before."""
    from momcare_platform.modules.pregnancy.vitals import devices as device_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.services import unassign_device  # noqa: PLC0415

    hospital_id = pregnancy.patient.organization_id
    returned = []
    for device in Device.objects.select_for_update().filter(assigned_pregnancy=pregnancy):
        if device.organization_id != hospital_id and device.loaned_organization_id != hospital_id:
            # An NGO band lent to HER stays with her and the loan carries on,
            # but it leaves the ended pregnancy: left on it, she could never
            # pair it again in a later pregnancy (pairing and unpairing both
            # need it free, or on an active one).
            if device.owner_ngo_id is not None:
                unassign_device(device=device, status=Device.STATUS_IN_STOCK)
            continue
        unassign_device(device=device, status=Device.STATUS_RETURNED)
        DeviceEvent.objects.create(
            organization_id=hospital_id,
            device=device,
            pregnancy=pregnancy,
            event_type=DeviceEvent.TYPE_UNPAIRED,
            message="Returned to the hospital: her care episode ended.",
            actor=by,
        )
        device_services._resolve_notices(device)  # noqa: SLF001 - same module family
        returned.append({"id": str(device.pk), "serial_number": device.serial_number})
    return returned


def live_alert_ids(pregnancy) -> list[str]:
    return [
        str(pk)
        for pk in Alert.objects.filter(pregnancy=pregnancy, status__in=Alert.LIVE_STATUSES)
        .order_by("raised_at")
        .values_list("pk", flat=True)
    ]


def _cancel_future_appointments(pregnancy) -> int:
    """Her visits booked on this episode that have not happened yet: each is
    cancelled through the service (the slot is freed, she is told), as a
    transfer does. They stayed booked before (review batch 31), and the
    reminder sweep emailed her about an antenatal visit after a loss."""
    from momcare_platform.modules.pregnancy.appointments import services as appointment_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.appointments.models import Appointment  # noqa: PLC0415

    upcoming = Appointment.objects.filter(
        pregnancy=pregnancy, status=Appointment.STATUS_BOOKED, starts_at__gt=timezone.now()
    )
    count = 0
    for appointment in upcoming:
        appointment_services.cancel(appointment, by=None, reason="Cancelled: her care episode has ended.")
        count += 1
    return count


@transaction.atomic
def default_ending(pregnancy) -> str:
    """How an episode with a recorded birth ended, when the clinician did not
    say: stillbirth when every baby is recorded stillborn, else delivered."""
    birth = birth_of(pregnancy)
    if birth is not None:
        outcomes = list(birth.newborns.values_list("outcome", flat=True))
        if outcomes and all(o in catalogue.STILLBIRTH_OUTCOMES for o in outcomes):
            return Pregnancy.STATUS_STILLBIRTH
    return Pregnancy.STATUS_DELIVERED


def end_episode(pregnancy, *, status: str, reason: str, by, outcome_date=None, note: str = "") -> dict:
    """End her episode (discharge), or refuse with an ``EpisodeError``.

    The pregnancy row is locked first, so an alert being raised at the same
    moment either commits before this check (and is found live -> 409) or
    waits for the lock and sees the episode ended (``alerts.services`` takes a
    key-share lock on the row before raising)."""
    locked = Pregnancy.objects.select_for_update().select_related("patient").get(pk=pregnancy.pk)
    if locked.status != Pregnancy.STATUS_ACTIVE:
        raise EpisodeError("This pregnancy episode has already ended.", code="episode_ended", status=409)
    if status == Pregnancy.STATUS_ACTIVE or status not in dict(Pregnancy.STATUS_CHOICES):
        raise EpisodeError("Choose how the pregnancy ended.", code="invalid_status", field="status")
    if reason not in dict(Pregnancy.DISCHARGE_REASON_CHOICES):
        raise EpisodeError("Choose a discharge reason.", code="invalid_reason", field="reason")
    live = live_alert_ids(locked)
    if live:
        raise EpisodeError(
            "She has live alerts. A clinician must resolve them before her episode can end; nothing was changed.",
            code="live_alerts",
            status=409,
            extra={"alert_ids": live},
        )
    today = local_today(locked)
    birth = birth_of(locked)
    if birth is not None:
        if status not in BIRTH_STATUSES:
            raise EpisodeError(
                "A birth is recorded for this pregnancy: it ended as delivered or stillbirth.",
                code="status_conflicts_with_birth",
                field="status",
            )
        if (
            status == Pregnancy.STATUS_STILLBIRTH
            and birth.newborns.filter(outcome__in=catalogue.BORN_ALIVE_OUTCOMES).exists()
        ):
            raise EpisodeError(
                "A baby of this birth was born alive: the pregnancy ended as delivered.",
                code="status_conflicts_with_birth",
                field="status",
            )
        outcome_date = birth.delivered_on
    outcome_date = outcome_date or today
    if outcome_date > today:
        raise EpisodeError("The outcome date cannot be in the future.", code="future_date", field="outcome_date")
    start = _pregnancy_start(locked)
    if start is not None and outcome_date < start:
        raise EpisodeError(
            "The outcome date cannot be before this pregnancy began.", code="before_pregnancy", field="outcome_date"
        )

    locked.status = status
    locked.outcome_date = outcome_date
    locked.discharged_at = timezone.now()
    locked.discharge_reason = reason
    locked.discharged_by = by
    locked.discharge_note = note.strip()
    locked.save(
        update_fields=[
            "status",
            "outcome_date",
            "discharged_at",
            "discharge_reason",
            "discharged_by",
            "discharge_note",
            "updated_at",
        ]
    )
    returned = _return_hospital_bands(locked, by=by)
    _cancel_future_appointments(locked)
    # The caller's object follows the row it describes.
    for field in ("status", "outcome_date", "discharged_at", "discharge_reason", "discharged_by", "discharge_note"):
        setattr(pregnancy, field, getattr(locked, field))
    return {"returned_devices": returned}


# ── The postnatal schedule ───────────────────────────────────────────────────


def pnc_visits(pregnancy):
    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    return list(
        ClinicalVisit.objects.filter(pregnancy=pregnancy, kind=ClinicalVisit.KIND_PNC)
        .only("id", "contact_number", "visited_at", "pregnancy_id", "fp_counselling_done", "fp_method_chosen")
        .order_by("visited_at", "id")
    )


def pnc_rows(pregnancy, birth: BirthRecord | None, visits, *, now=None) -> list[dict]:
    if birth is None:
        return []
    held: dict[int, list] = {}
    for visit in visits:
        if visit.contact_number:
            held.setdefault(visit.contact_number, []).append(visit)
    return pnc_schedule.contact_statuses(
        delivered_at=birth.delivered_at,
        now=now or timezone.now(),
        held=held,
        ended_at=pregnancy.discharged_at if not pregnancy.is_active else None,
    )


def pregnancies_with_pnc_contact_due(pregnancies, *, now):
    """Active pregnancies with a postnatal contact ``due`` or ``overdue`` now
    -- ``pnc_schedule.status_of`` as SQL. Per contact: the birth was between
    (next window start) and (this window start) hours ago, and no postnatal
    visit holds this or a later contact."""
    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    condition = Q()
    for contact in pnc_schedule.CONTACTS:
        births = BirthRecord.objects.filter(
            pregnancy=OuterRef("pk"), delivered_at__lte=now - timedelta(hours=contact.start_hours)
        )
        following = pnc_schedule.next_window_start(contact.number)
        if following is not None:
            births = births.filter(delivered_at__gt=now - timedelta(hours=following))
        held = ClinicalVisit.objects.filter(
            pregnancy=OuterRef("pk"), kind=ClinicalVisit.KIND_PNC, contact_number__gte=contact.number
        )
        condition |= Q(Exists(births)) & ~Q(Exists(held))
    return pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).filter(condition)


def patients_with_pnc_contact_due(queryset, now=None):
    """``?care_activity=postnatal_contact_due`` and its dashboard count."""
    now = now or timezone.now()
    due = pregnancies_with_pnc_contact_due(Pregnancy.objects.filter(patient=OuterRef("pk")), now=now)
    return queryset.filter(Exists(due))


# ── Display flags (computed on read, never alerts) ───────────────────────────


def birth_flags(record: BirthRecord) -> list[str]:
    flags = []
    if record.estimated_blood_loss_ml is not None and record.estimated_blood_loss_ml >= catalogue.PPH_BLOOD_LOSS_ML:
        flags.append("blood_loss_500_ml_or_more")
    return flags
