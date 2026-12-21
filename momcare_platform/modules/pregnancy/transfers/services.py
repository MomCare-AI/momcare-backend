"""Requesting, deciding and carrying out a patient transfer (Phase 11, D24).

The acceptance (``accept_transfer``) is one transaction under ``bypass_rls()``:
it is cross-tenant by definition -- it reads the sender's rows, writes the
sender's history copy, and moves rows from one hospital's tenant into the
other's, which no single hospital's RLS context can do (an UPDATE must see the
row under the old tenant and pass the policy under the new one). The caller's
right to do it is checked first, in the receiving hospital's own scoped
session; the bypass starts only after that.

What moves, and how
-------------------
Most of her record follows the patient by itself: readings, risk assessments,
alerts and their events, care plans, monitoring sessions/notes/statuses,
analytics and the AI summary are reached in their RLS policies through
``patient -> location -> organization`` or ``patient.organization``, so moving
the patient (both columns) moves them. Every table that carries its **own**
``organization`` column for a patient's row is updated here, by name, in
``_DENORMALISED``; a test asserts the list covers every such model, so a new
table cannot be forgotten silently.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.services import ensure_default_location
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.organization.models import Organization
from momcare_platform.modules.pregnancy.transfers.models import PatientTransfer, PatientTransferEvent
from momcare_platform.modules.pregnancy.transfers.snapshot import build_snapshot, mask_national_id


@dataclass
class TransferError(Exception):
    """A refusal the API turns into ``status`` with ``detail`` (and ``code``)."""

    detail: str
    status: int = 400
    code: str = ""

    def __str__(self) -> str:
        return self.detail


# (app_label, model, lookup to her rows) for every table with its own
# ``organization`` column holding rows of her record. ``patient``-keyed rows by
# ``patient``, pregnancy-keyed ones by ``pregnancy__in``. Appointments are
# deliberately absent (they stay with the sender; see ``_cancel_future``), as
# are band applications and emergency cases (NGO links stay unchanged).
_DENORMALISED: tuple[tuple[str, str, str], ...] = (
    ("patients", "PatientConsent", "patient"),
    ("patients", "EmergencyContact", "patient"),
    ("media", "MediaAsset", "patient"),
    ("labs", "LabReview", "patient"),
    ("labs", "LabResult", "patient"),
    ("symptoms", "SymptomReport", "patient"),
    ("guidance", "PatientInstruction", "patient"),
    ("care_plans", "PlanCorrection", "patient"),
    ("monitoring", "DataBound", "patient"),
    ("monitoring", "DataBoundChange", "patient"),
    ("adherence", "MedicationSchedule", "pregnancy"),
    ("adherence", "MedicationDose", "pregnancy"),
    ("adherence", "MedicationMissedFlag", "pregnancy"),
    ("adherence", "ExerciseLog", "pregnancy"),
    # Phase 14: her food log and meal photos are her record (the photo's
    # MediaAsset moves with the other documents above).
    ("nutrition", "MealEntry", "patient"),
    ("nutrition", "MealPhoto", "patient"),
    # 11 Dec 2026: her water log is her record too.
    ("nutrition", "HydrationEntry", "patient"),
    # Phase 16: her antenatal visits are her clinical record (design 4.2).
    ("visits", "ClinicalVisit", "pregnancy"),
    # Phase 17: what clinicians recorded on her reminders (GDM screen, Td
    # doses, ...) is her record too. Append-only in the database except for
    # exactly this column (reminders.0002).
    ("reminders", "ClinicalReminderAction", "pregnancy"),
    # Phase 18 (design 4.2): her birth and babies, and her screenings with
    # their follow-ups, are her clinical record. The screening tables are
    # append-only except for exactly this column (mental_health.0002); they are
    # never copied into the sender's snapshot.
    ("delivery", "BirthRecord", "pregnancy"),
    ("delivery", "Newborn", "pregnancy"),
    ("mental_health", "MentalHealthScreening", "pregnancy"),
    ("mental_health", "ScreeningFollowUp", "pregnancy"),
    # Phase 19 (design 4.2): her movement log, contraction sessions and birth
    # plan are her record. (A birth-plan draft on her account has no hospital
    # and no pregnancy: nothing to move. Family grants have no organization.)
    ("companion", "FetalMovementLog", "pregnancy"),
    ("companion", "ContractionSession", "pregnancy"),
    ("companion", "BirthPlan", "pregnancy"),
)
# Rows reached through another moved row rather than the patient.
_DENORMALISED_VIA: tuple[tuple[str, str, str, str, str], ...] = (
    # (app, model, fk to the parent, parent app, parent model)
    ("patients", "PatientConsentEvent", "consent", "patients", "PatientConsent"),
    ("media", "DocumentExtraction", "asset", "media", "MediaAsset"),
)
# Phase 13: hot tables whose ``organization`` column the database derives and
# moves itself (``alerts.0006``: when her patient row changes hospital, a
# trigger re-writes the copy on her pregnancies' rows). Not re-written here --
# a second pass over every reading she ever had would double the cost of the
# move -- but checked after it (``_check_derived``), so a dropped trigger fails
# the acceptance instead of leaving her readings in the sender's tenant.
# (app, model, lookup to her rows)
DERIVED_BY_DATABASE: tuple[tuple[str, str, str], ...] = (
    ("monitoring", "VitalReading", "pregnancy_id__in"),
    ("monitoring", "RiskAssessment", "pregnancy_id__in"),
    ("alerts", "Alert", "pregnancy_id__in"),
    ("alerts", "AlertEvent", "alert__pregnancy_id__in"),
)
# Tables with an organization column that hold her rows but deliberately do
# NOT move -- listed so the completeness test can tell "decided" from "forgot".
KEPT_WITH_SENDER = {
    ("appointments", "Appointment"): "bookings at the sender's sites; future ones are cancelled",
    ("patients", "PatientJoinRequest"): "the sender's own decision record",
    ("bands", "BandApplication"): "an NGO link: unchanged (D24)",
    ("emergencies", "EmergencyCase"): "an NGO link; refused while one is open",
    ("emergencies", "CoordinationNote"): "belongs to its emergency case",
    ("monitoring", "DeviceEvent"): "the band owner's history; an NGO band she keeps moves its events",
    ("monitoring", "Device"): "hospital inventory: the sender's band is returned to it",
    # Phase 15: a cuff-vs-band comparison is the measuring hospital's
    # device-quality record; the band's values are copied onto it, so it never
    # needs her (moved) readings.
    ("monitoring", "DeviceCalibrationCheck"): "the measuring hospital's band-calibration record",
    ("notifications", "Notification"): "staff inboxes stay; only her own feed moves",
    ("notifications", "EmailOutbox"): "a delivery log of the sender's emails",
    # Phase 12: its file is a hospital report (no patient on the asset), never
    # part of her record; a patient-list export the sender made stays its own.
    ("reports", "ReportExport"): "a hospital's own report file; never on her record",
    # Phase 13: her own file request, read only by her (by account, under the
    # bypass); its file has no hospital at all.
    ("privacy", "PatientDataExport"): "her own data-export request; read by her account, not by a hospital",
    # Phase 17 (design 4.2): staff work at the sender's sites. Her open tasks
    # there are cancelled by the acceptance; a handover is the sender's shift
    # record. Both carry her name as copied when written.
    ("clinical_tasks", "ClinicalTask"): "the sender's staff work; her open tasks are cancelled",
    ("clinical_tasks", "HandoverItem"): "the sender's shift record",
    # Phase 18 (design 4.2): a generated PDF that expires within a day; its file
    # has no patient on it.
    ("reports", "PatientPrintout"): "a generated file of the sender's, expiring within a day",
    # Phase 21 (design 4.2): the record of the community referral that
    # hospital received; the NGO keeps reading "enrolled" from the referral.
    ("community", "CommunityReferralLink"): "the referral the sender received; the NGO keeps seeing 'enrolled'",
    # Phase 23: hospital records that only point at a generated / uploaded file
    # (no patient on it) -- never part of her record.
    ("billing", "Invoice"): "the hospital's own bill; its PDF has no patient on it",
    ("bulk_import", "ImportJob"): "the sender's own import record; its CSV has no patient on it",
    # Care messaging (21 Dec 2026): a conversation with the sender's staff is
    # their work record; its open messages are closed as "transferred" (and
    # their task cancelled with her other open tasks). Her data export still
    # holds every message (it reads by her patient row, under the bypass).
    ("messaging", "CareMessage"): "a conversation with the sender's staff; open messages closed as transferred",
}


# ── Who may act ──────────────────────────────────────────────────────────────


def _name(user) -> str:
    return (user.get_full_name() or user.email) if user is not None else ""


def _event(transfer, kind: str, *, side: str, detail: str = "", data=None, actor=None) -> PatientTransferEvent:
    return PatientTransferEvent.objects.create(
        transfer=transfer,
        kind=kind,
        side=side,
        detail=detail[:255],
        data=data or {},
        actor=actor,
        actor_name=_name(actor),
    )


def _deciders(organization_id) -> list:
    """Who hears that a transfer is waiting: the receiver's administrators
    and care managers (the two roles that may accept or decline)."""
    User = apps.get_model("users", "User")
    with bypass_rls():
        return list(
            User.objects.filter(
                organization_id=organization_id,
                is_active=True,
                role__code__in=(settings.ROLE_HOSPITAL_ADMIN, settings.ROLE_CARE_MANAGER),
            )
        )


def _tell(users, text: str, transfer, notification_type: str = Notification.TYPE_TRANSFER_UPDATED) -> None:
    notify(
        [u for u in users if u is not None],
        notification_type=notification_type,
        text=text,
        target_kind=Notification.TARGET_TRANSFER,
        target_id=transfer.id,
    )


def _user(user_id) -> list:
    """A user of either hospital, by id. Under the bypass: the receiver's
    session cannot read the sender's requester (and the reverse)."""
    User = apps.get_model("users", "User")
    with bypass_rls():
        return list(User.objects.filter(pk=user_id, is_active=True))


def _open_emergency(patient) -> bool:
    EmergencyCase = apps.get_model("emergencies", "EmergencyCase")
    with bypass_rls():
        return EmergencyCase.objects.filter(
            Q(patient=patient) | (Q(patient_user_id=patient.user_id) if patient.user_id else Q(pk__in=[])),
            status__in=EmergencyCase.OPEN_STATUSES,
        ).exists()


# ── Request ──────────────────────────────────────────────────────────────────


def patient_summary(patient) -> dict:
    """What the receiver may see before it accepts: who, not what is wrong."""
    return {
        "first_name": patient.first_name,
        "last_name": patient.last_name,
        "date_of_birth": patient.date_of_birth.isoformat() if patient.date_of_birth else None,
        "national_id_masked": mask_national_id(patient.national_id),
        "city": patient.city,
    }


@transaction.atomic
def request_transfer(*, patient, to_organization_id, to_location_id=None, reason: str, note: str, by):
    """The sending hospital asks another hospital to take her on.

    ``patient`` was found through the caller's own scoped queryset. The
    receiving hospital is looked up under the bypass (the sender cannot see
    another hospital's row), and only approved, active ones exist for this
    purpose: the same 404 for a wrong id and an unapproved hospital, as in the
    hospital directory she uses herself.
    """
    if not patient.is_active:
        raise TransferError("A deactivated patient cannot be transferred. Reactivate her first.", 409, "inactive")
    if str(to_organization_id) == str(patient.organization_id):
        raise TransferError("A patient cannot be transferred to her own hospital.", 400, "same_hospital")
    Location = apps.get_model("locations", "Location")
    with bypass_rls():
        receiver = Organization.objects.filter(
            pk=to_organization_id, status=Organization.STATUS_APPROVED, is_active=True
        ).first()
        if receiver is None:
            raise TransferError("Hospital not found.", 404, "hospital_not_found")
        location = None
        if to_location_id:
            location = Location.objects.filter(pk=to_location_id, organization=receiver, is_active=True).first()
            if location is None:
                raise TransferError("Choose one of the receiving hospital's branches.", 400, "bad_location")
    if _open_emergency(patient):
        raise TransferError("She has an open emergency case. Close it before transferring her.", 409, "open_emergency")
    if PatientTransfer.objects.filter(patient=patient, status__in=PatientTransfer.OPEN_STATUSES).exists():
        raise TransferError("She already has a transfer waiting for an answer.", 409, "already_open")

    try:
        with transaction.atomic():
            transfer = PatientTransfer.objects.create(
                patient=patient,
                from_organization_id=patient.organization_id,
                from_location_id=patient.location_id,
                to_organization=receiver,
                to_location=location,
                from_organization_name=patient.organization.name,
                to_organization_name=receiver.name,
                to_location_name=location.name if location else "",
                reason=reason,
                note=note,
                patient_summary=patient_summary(patient),
                requested_by=by,
                requested_by_name=_name(by),
            )
    except IntegrityError as exc:
        # Two requests at once: the partial unique index keeps one.
        if "one_open_transfer_per_patient" in str(exc):
            raise TransferError("She already has a transfer waiting for an answer.", 409, "already_open") from None
        raise
    _event(
        transfer,
        PatientTransferEvent.KIND_REQUESTED,
        side=PatientTransferEvent.SIDE_SENDER,
        detail=f"{transfer.from_organization_name} asked {receiver.name} to take her on.",
        actor=by,
    )
    _tell(
        _deciders(receiver.id),
        f"{transfer.from_organization_name} asked to transfer {patient.full_name} to your hospital.",
        transfer,
        Notification.TYPE_TRANSFER_REQUESTED,
    )
    return transfer


# ── Decline / cancel ─────────────────────────────────────────────────────────


def _locked(transfer_id, **scope) -> PatientTransfer:
    """The transfer row, locked: decisions on one transfer run one at a time,
    so an accept racing a cancel (or a second accept) waits and then sees the
    first one's outcome."""
    found = PatientTransfer.objects.select_for_update(of=("self",)).filter(pk=transfer_id, **scope).first()
    if found is None:
        raise TransferError("Transfer not found.", 404, "not_found")
    return found


def _refuse_unless_requested(transfer) -> None:
    if transfer.status != PatientTransfer.STATUS_REQUESTED:
        raise TransferError(f"This transfer was already {transfer.status}.", 409, "already_decided")


@transaction.atomic
def decline_transfer(transfer_id, *, by, reason: str) -> PatientTransfer:
    transfer = _locked(transfer_id, to_organization_id=by.organization_id)
    _refuse_unless_requested(transfer)
    now = timezone.now()
    transfer.status = PatientTransfer.STATUS_DECLINED
    transfer.decided_by = by
    transfer.decided_by_name = _name(by)
    transfer.decided_at = now
    transfer.decline_reason = reason
    transfer.save(
        update_fields=["status", "decided_by", "decided_by_name", "decided_at", "decline_reason", "updated_at"]
    )
    _event(
        transfer,
        PatientTransferEvent.KIND_DECLINED,
        side=PatientTransferEvent.SIDE_RECEIVER,
        detail=f"Declined: {reason}",
        actor=by,
    )
    _tell(
        _user(transfer.requested_by_id),
        f"{transfer.to_organization_name} declined the transfer of "
        f"{transfer.patient_summary.get('first_name', '')} {transfer.patient_summary.get('last_name', '')}.",
        transfer,
    )
    return transfer


@transaction.atomic
def cancel_transfer(transfer_id, *, by, reason: str = "") -> PatientTransfer:
    transfer = _locked(transfer_id, from_organization_id=by.organization_id)
    _refuse_unless_requested(transfer)
    transfer.status = PatientTransfer.STATUS_CANCELLED
    transfer.cancelled_by = by
    transfer.cancelled_by_name = _name(by)
    transfer.cancelled_at = timezone.now()
    transfer.cancel_reason = reason
    transfer.save(
        update_fields=["status", "cancelled_by", "cancelled_by_name", "cancelled_at", "cancel_reason", "updated_at"]
    )
    _event(
        transfer,
        PatientTransferEvent.KIND_CANCELLED,
        side=PatientTransferEvent.SIDE_SENDER,
        detail=f"Withdrawn by {transfer.from_organization_name}." + (f" {reason}" if reason else ""),
        actor=by,
    )
    _tell(
        _deciders(transfer.to_organization_id),
        f"{transfer.from_organization_name} withdrew its transfer request.",
        transfer,
    )
    return transfer


def record_blocked_accept(transfer_id, *, by, detail: str) -> None:
    """An acceptance refused before anything moved still leaves a trace.

    Written in its own transaction after the refused one rolled back (the
    event inside it would have rolled back too)."""
    with bypass_rls():
        transfer = PatientTransfer.objects.filter(pk=transfer_id).first()
        if transfer is not None:
            _event(
                transfer,
                PatientTransferEvent.KIND_ACCEPT_BLOCKED,
                side=PatientTransferEvent.SIDE_RECEIVER,
                detail=detail,
                actor=by,
            )


# ── Accept: the move ─────────────────────────────────────────────────────────


def _model(app_label: str, name: str):
    return apps.get_model(app_label, name)


def _move_denormalised(patient, pregnancy_ids, receiver_id) -> dict[str, int]:
    moved: dict[str, int] = {}
    for app_label, name, key in _DENORMALISED:
        model = _model(app_label, name)
        rows = model.objects.filter(
            **({"patient": patient} if key == "patient" else {"pregnancy_id__in": pregnancy_ids})
        )
        moved[f"{app_label}.{name}"] = rows.update(organization_id=receiver_id)
    for app_label, name, fk, parent_app, parent_name in _DENORMALISED_VIA:
        parent = _model(parent_app, parent_name)
        parent_key = next(k for a, n, k in _DENORMALISED if (a, n) == (parent_app, parent_name))
        parents = parent.objects.filter(
            **({"patient": patient} if parent_key == "patient" else {"pregnancy_id__in": pregnancy_ids})
        )
        moved[f"{app_label}.{name}"] = (
            _model(app_label, name).objects.filter(**{f"{fk}__in": parents}).update(organization_id=receiver_id)
        )
    return moved


def _check_derived(pregnancy_ids, receiver_id) -> None:
    """Every derived copy now names the receiver, or nothing moves at all."""
    for app_label, name, lookup in DERIVED_BY_DATABASE:
        stale = _model(app_label, name).objects.filter(**{lookup: pregnancy_ids}).exclude(organization_id=receiver_id)
        if stale.exists():
            raise TransferError(
                f"{app_label}.{name} rows did not move with her; nothing was transferred.",
                status=500,
                code="not_moved",
            )


def _devices(patient, pregnancy_ids, sender_id, receiver_id, *, actor) -> list[dict]:
    """A band of the sender's (owned, or lent to it by an NGO) goes back to the
    sender's shelf; an NGO band lent to *her* stays on her (band loans
    unchanged, D24), and its notices follow her to the receiver."""
    Device = _model("monitoring", "Device")
    DeviceEvent = _model("monitoring", "DeviceEvent")
    from momcare_platform.modules.pregnancy.vitals import devices as device_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.services import unassign_device  # noqa: PLC0415

    returned = []
    for device in Device.objects.select_for_update().filter(assigned_pregnancy_id__in=pregnancy_ids):
        if device.organization_id == sender_id or device.loaned_organization_id == sender_id:
            pregnancy = device.assigned_pregnancy
            unassign_device(device=device, status=Device.STATUS_RETURNED)
            DeviceEvent.objects.create(
                organization_id=sender_id,
                device=device,
                pregnancy=pregnancy,
                event_type=DeviceEvent.TYPE_UNPAIRED,
                message="Returned to the hospital: she was transferred to another hospital.",
                actor=actor,
            )
            device_services._resolve_notices(device)  # noqa: SLF001 - same module family
            returned.append({"serial_number": device.serial_number})
        else:
            DeviceEvent.objects.filter(device=device, pregnancy_id__in=pregnancy_ids).update(
                organization_id=receiver_id
            )
    return returned


def _cancel_future(patient, *, receiver_name: str) -> int:
    """Her booked visits at the sender that have not happened yet. The
    service cancels each one (freeing the slot) and tells her in the app."""
    Appointment = _model("appointments", "Appointment")
    from momcare_platform.modules.pregnancy.appointments import services as appointment_services  # noqa: PLC0415

    count = 0
    upcoming = Appointment.objects.filter(
        patient=patient, status=Appointment.STATUS_BOOKED, starts_at__gt=timezone.now()
    )
    for appointment in upcoming:
        appointment_services.cancel(
            appointment, by=None, reason=f"Cancelled: she was transferred to {receiver_name}."[:500]
        )
        count += 1
    return count


def _reroute_alerts(pregnancy_ids, *, from_name: str, to_name: str, actor) -> list[dict]:
    Alert = _model("alerts", "Alert")
    from momcare_platform.modules.pregnancy.alerts.services import reroute_for_transfer  # noqa: PLC0415

    rerouted = []
    for alert in Alert.objects.select_for_update(of=("self",)).filter(
        pregnancy_id__in=pregnancy_ids, status__in=Alert.LIVE_STATUSES
    ):
        reroute_for_transfer(alert, from_name=from_name, to_name=to_name, actor=actor)
        alert.refresh_from_db(fields=["tier"])
        rerouted.append({"id": str(alert.id), "level": alert.level, "source": alert.source, "tier": alert.tier})
    return rerouted


def _check_identifiers(patient, receiver, mrn: str | None) -> None:
    """The receiving hospital's own uniqueness rules, before anything moves."""
    Patient = _model("patients", "Patient")
    if patient.national_id and (
        Patient.objects.filter(organization=receiver, national_id=patient.national_id).exclude(pk=patient.pk).exists()
    ):
        raise TransferError(
            "A patient with the same national ID is already registered at your hospital. Resolve the "
            "duplicate record (or ask the sending hospital to correct the ID) before accepting; the "
            "transfer stays open.",
            409,
            "national_id_conflict",
        )
    if mrn and Patient.objects.filter(organization=receiver, mrn__iexact=mrn).exclude(pk=patient.pk).exists():
        raise TransferError(
            "A patient with this MRN already exists at your hospital. Choose another MRN.", 409, "mrn_conflict"
        )


def accept_transfer(transfer_id, *, by, location_id=None, mrn: str | None = None) -> PatientTransfer:
    """The receiving hospital accepts: everything below happens, or nothing."""
    Location = _model("locations", "Location")
    Patient = _model("patients", "Patient")
    Pregnancy = _model("patients", "Pregnancy")
    User = _model("users", "User")
    Notification_ = Notification

    with bypass_rls(), transaction.atomic():
        transfer = _locked(transfer_id, to_organization_id=by.organization_id)
        _refuse_unless_requested(transfer)
        receiver = Organization.objects.get(pk=transfer.to_organization_id)
        if receiver.status != Organization.STATUS_APPROVED or not receiver.is_active:
            raise TransferError("Your hospital cannot accept patients right now.", 409, "receiver_unavailable")
        patient = (
            Patient.objects.select_for_update(of=("self",))
            .select_related("location", "organization")
            .get(pk=transfer.patient_id)
        )
        sender_id = transfer.from_organization_id
        if patient.organization_id != sender_id:
            raise TransferError("She is no longer at the sending hospital.", 409, "stale")
        if not patient.is_active:
            # Review batch 41: requesting refuses a deactivated patient, but she
            # could be deactivated after the request (a death, care ended) and
            # the receiver's accept then moved a closed record and her account.
            raise TransferError("She was deactivated at the sending hospital.", 409, "inactive")
        if _open_emergency(patient):
            raise TransferError(
                "She has an open emergency case; it must be closed before she can be transferred.",
                409,
                "open_emergency",
            )
        mrn = (mrn or "").strip() or None
        _check_identifiers(patient, receiver, mrn)

        location = None
        if location_id:
            location = Location.objects.filter(pk=location_id, organization=receiver, is_active=True).first()
            if location is None:
                raise TransferError("Choose one of your hospital's active branches.", 400, "bad_location")
        if location is None and transfer.to_location_id:
            location = Location.objects.filter(pk=transfer.to_location_id, is_active=True).first()
        if location is None:
            location = ensure_default_location(receiver)

        now = timezone.now()
        side_r, side_s, system = (
            PatientTransferEvent.SIDE_RECEIVER,
            PatientTransferEvent.SIDE_SENDER,
            PatientTransferEvent.SIDE_SYSTEM,
        )
        transfer.status = PatientTransfer.STATUS_ACCEPTED
        transfer.decided_by = by
        transfer.decided_by_name = _name(by)
        transfer.decided_at = now
        transfer.save(update_fields=["status", "decided_by", "decided_by_name", "decided_at", "updated_at"])
        _event(transfer, PatientTransferEvent.KIND_ACCEPTED, side=side_r, detail="Accepted.", actor=by)

        # 1. The sender's frozen history, before anything moves.
        snapshot = build_snapshot(transfer, patient, at=now)
        _event(
            transfer,
            PatientTransferEvent.KIND_SNAPSHOT_WRITTEN,
            side=side_s,
            detail=f"Read-only copy kept by {transfer.from_organization_name} ({snapshot.reading_count} readings).",
            data={"reading_count": snapshot.reading_count},
        )

        pregnancies = list(Pregnancy.objects.select_for_update().filter(patient=patient))
        pregnancy_ids = [p.id for p in pregnancies]

        # 2. Future bookings at the sender (before her record leaves it).
        cancelled = _cancel_future(patient, receiver_name=receiver.name)
        _event(
            transfer,
            PatientTransferEvent.KIND_APPOINTMENTS_CANCELLED,
            side=side_s,
            detail=f"{cancelled} future appointment(s) at {transfer.from_organization_name} cancelled.",
            data={"count": cancelled},
        )

        # 2b. Her open tasks at the sender (Phase 17): its staff's work, not hers.
        from momcare_platform.modules.pregnancy.clinical_tasks.services import (  # noqa: PLC0415
            cancel_open_tasks_for_transfer,
        )

        cancelled_tasks = cancel_open_tasks_for_transfer(patient, sender_id=sender_id, receiver_name=receiver.name)
        # Her messages there (care messaging): kept with the sender, closed.
        from momcare_platform.modules.pregnancy.messaging.services import close_for_transfer  # noqa: PLC0415

        close_for_transfer(patient, sender_id=sender_id)
        _event(
            transfer,
            PatientTransferEvent.KIND_TASKS_CANCELLED,
            side=side_s,
            detail=f"{cancelled_tasks} open task(s) about her at {transfer.from_organization_name} cancelled.",
            data={"count": cancelled_tasks},
        )

        # 3. The sender's band goes back to its shelf.
        returned = _devices(patient, pregnancy_ids, sender_id, receiver.id, actor=by)
        _event(
            transfer,
            PatientTransferEvent.KIND_BAND_RETURNED,
            side=side_s,
            detail=(
                f"{len(returned)} band(s) returned to {transfer.from_organization_name}'s inventory."
                if returned
                else "No band of the sending hospital was on her pregnancy."
            ),
            data={"bands": returned},
        )

        # 4. The care team is the sender's staff: cleared, for the receiver to
        # assign. Kept in the snapshot and named here.
        previous_team = {
            str(p.id): {role: str(getattr(p, f"{role}_id") or "") for role in ("provider", "nurse", "care_manager")}
            for p in pregnancies
        }
        Pregnancy.objects.filter(pk__in=pregnancy_ids).update(
            provider=None, nurse=None, care_manager=None, updated_at=now
        )
        _event(
            transfer,
            PatientTransferEvent.KIND_CARE_TEAM_CLEARED,
            side=side_r,
            detail="Care team cleared: the receiving hospital assigns its own doctor, nurse and care manager.",
            data={"previous": previous_team},
        )

        # 5. The record itself.
        patient.location = location
        patient.organization = receiver
        # The MRN is the sender's own numbering; the receiver's, or none.
        patient.mrn = mrn
        # The referral contact is an entry in the sender's own list.
        patient.secondary_provider = None
        patient.save(update_fields=["location", "organization", "mrn", "secondary_provider", "updated_at"])
        moved = _move_denormalised(patient, pregnancy_ids, receiver.id)
        _check_derived(pregnancy_ids, receiver.id)
        # Her documents carry the branch they were filed at, too.
        _model("media", "MediaAsset").objects.filter(patient=patient, location__isnull=False).update(location=location)
        if patient.user_id:
            moved["notifications.Notification"] = Notification_.objects.filter(
                recipient_id=patient.user_id, organization_id=sender_id
            ).update(organization_id=receiver.id)
        moved["patients.Pregnancy"] = len(pregnancy_ids)
        _event(
            transfer,
            PatientTransferEvent.KIND_RECORD_MOVED,
            side=system,
            detail=f"Her record moved to {receiver.name}, {location.name}.",
            data={"rows": moved},
        )

        # 6. Live alerts: the receiver's ladder, from its first rung.
        rerouted = _reroute_alerts(
            pregnancy_ids, from_name=transfer.from_organization_name, to_name=receiver.name, actor=by
        )
        _event(
            transfer,
            PatientTransferEvent.KIND_ALERTS_REROUTED,
            side=side_r,
            detail=f"{len(rerouted)} live alert(s) handed to {receiver.name}'s escalation ladder.",
            data={"alerts": rerouted},
        )

        # 7. Her app follows: her account joins the receiving hospital. Her
        # next token refresh re-reads it (RefreshView), so the app moves on
        # its own; an access token minted before this answers 401 until then.
        account = None
        if patient.user_id:
            account = User.objects.select_for_update().get(pk=patient.user_id)
            account.organization = receiver
            account.save(update_fields=["organization", "updated_at"])
            # Phase 13: a closure request still waiting is decided by the
            # hospital that now has her (decided ones stay as the sender's record).
            _model("privacy", "AccountClosureRequest").objects.filter(
                user_id=account.pk, status="pending", organization_id=sender_id
            ).update(organization_id=receiver.id, updated_at=timezone.now())
            _event(transfer, PatientTransferEvent.KIND_ACCOUNT_MOVED, side=system, detail="Her app account moved.")

            notify(
                [account],
                notification_type=Notification_.TYPE_HOSPITAL_CHANGED,
                text=f"Your care has moved from {transfer.from_organization_name} to {receiver.name}.",
                target_kind=Notification_.TARGET_TRANSFER,
                target_id=transfer.id,
            )
            _event(
                transfer, PatientTransferEvent.KIND_PATIENT_NOTIFIED, side=system, detail="She was told in the app."
            )

        transfer.status = PatientTransfer.STATUS_COMPLETED
        transfer.completed_at = timezone.now()
        transfer.final_location = location
        transfer.final_location_name = location.name
        transfer.summary = {
            "rows_moved": moved,
            "appointments_cancelled": cancelled,
            "tasks_cancelled": cancelled_tasks,
            "bands_returned": returned,
            "alerts_rerouted": rerouted,
            "snapshot_id": str(snapshot.id),
            "patient_has_app": account is not None,
        }
        transfer.save(
            update_fields=["status", "completed_at", "final_location", "final_location_name", "summary", "updated_at"]
        )
        _event(
            transfer,
            PatientTransferEvent.KIND_COMPLETED,
            side=system,
            detail=f"Transfer completed: she is now {receiver.name}'s patient.",
        )
        _tell(
            _user(transfer.requested_by_id),
            f"{receiver.name} accepted the transfer of {patient.full_name}; her record has moved.",
            transfer,
        )

        # The AI summary describes her as the sender knew her: refreshed for
        # the receiver after the commit (never inside this transaction, which
        # holds her row locked; without a broker the refresh runs inline).
        from momcare_platform.core.ai.services import schedule_patient_summary  # noqa: PLC0415

        transaction.on_commit(lambda: schedule_patient_summary(patient, after_commit=True))
    return transfer
