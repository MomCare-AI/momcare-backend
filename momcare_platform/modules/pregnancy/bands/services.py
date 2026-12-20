"""The NGO band programme's rules (Phase 10A).

Band lifecycle (the frontend's ``ngoRepository.ts``, followed exactly):

    in_stock --allocate (to an approved application) / lend to a hospital--> deployed
    deployed --recall--> recall_pending
    deployed | recall_pending --mark returned--> returned
    returned --restock--> in_stock
    in_stock | returned --retire (reason)--> retired

On top of ``deployed`` the API shows two live states from Phase 5's status
pings -- ``offline`` (no sync for over 4 hours) and ``low_battery`` (below
20 %) -- which are read, never stored. The NGO sees battery and last sync only;
nothing in this module reads a reading.

Applications: pending -> approved | rejected (a rejection needs a reason); an
approved application gets a band allocated once. Her name, area and band are
shown to the NGO only while she consents to the NGO band programme (D22).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, Greatest, Upper
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.consents import has_consent, record_consent
from momcare_platform.core.patients.models import (
    CONSENT_GRANTED,
    CONSENT_NGO_BAND_PROGRAMME,
    CONSENT_VIA_PATIENT_APP,
    CONSENT_VIA_STAFF,
)
from momcare_platform.modules.pregnancy.bands.models import BandApplication, BandEvent, BandLoan, NgoTask
from momcare_platform.modules.pregnancy.vitals.devices import LOW_BATTERY_PCT, OFFLINE_AFTER
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent

MAX_BATCH = 200
IN_FIELD = (Device.NGO_DEPLOYED, Device.NGO_RECALL_PENDING)

# Display states (the frontend's BandStatus).
LIVE_OFFLINE = "offline"
LIVE_LOW_BATTERY = "low_battery"
DISPLAY_STATUSES = (
    Device.NGO_IN_STOCK,
    Device.NGO_DEPLOYED,
    LIVE_OFFLINE,
    LIVE_LOW_BATTERY,
    Device.NGO_RECALL_PENDING,
    Device.NGO_RETURNED,
    Device.NGO_RETIRED,
)

# Field tasks: product thresholds (not clinical lines), stated in the design doc.
LOW_BATTERY_EPISODES = 2  # low-battery notices within ...
LOW_BATTERY_WINDOW = timedelta(days=7)
RETURN_DUE_AHEAD = timedelta(days=3)  # a task this long before the due date
OFFLINE_TASK_DUE = timedelta(days=1)
LOW_BATTERY_TASK_DUE = timedelta(days=2)


class BandError(Exception):
    def __init__(self, message: str, code: str = "invalid", status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


def _event(device: Device, event_type: str, *, actor=None, note: str = "") -> BandEvent:
    return BandEvent.objects.create(
        ngo_id=owner_of(device), device=device, event_type=event_type, note=(note or "")[:500], actor=actor
    )


def owner_of(device: Device):
    """The owning NGO's id of an NGO band (every band handled here is one)."""
    if device.owner_ngo_id is None:
        raise BandError("This band does not belong to an NGO.", "not_an_ngo_band")
    return device.owner_ngo_id


def open_loan(device: Device) -> BandLoan | None:
    return BandLoan.objects.filter(device=device, returned_at__isnull=True).first()


def live_status(device: Device, loan: BandLoan | None = None, *, now: datetime | None = None) -> str:
    """The display status. ``deployed`` becomes ``offline`` after 4 hours
    without a sync (counted from the loan when it never synced) and
    ``low_battery`` below 20 % -- the Phase 5 thresholds. A sync from before
    this loan (the band's previous holder) is not this loan's: review batch 60
    found a re-lent band shown offline, at its old battery, minutes after it
    was handed over."""
    if device.ngo_status != Device.NGO_DEPLOYED:
        return device.ngo_status
    now = now or timezone.now()
    seen = device.last_seen_at
    synced_this_loan = seen is not None and (loan is None or seen >= loan.loaned_at)
    if not synced_this_loan:
        seen = loan.loaned_at if loan is not None else None
    if seen is not None and seen < now - OFFLINE_AFTER:
        return LIVE_OFFLINE
    if synced_this_loan and device.battery_pct is not None and device.battery_pct < LOW_BATTERY_PCT:
        return LIVE_LOW_BATTERY
    return Device.NGO_DEPLOYED


def account(user_id):
    """A stand-in User carrying only its id. An NGO session cannot read a
    mother's account row (``users_user`` admits only its own members), and
    nothing here needs more than the id: consent checks key on it, and
    notifications read the row themselves (``_notify_user``)."""
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    return User(pk=user_id)


class ConsentSnapshot:
    """The band-programme answers of everyone on one list page, read in two
    queries instead of two per row (``consent_snapshot``). The per-row checks
    below take it when given and read the same rows themselves otherwise."""

    def __init__(self, users: set, records: dict):
        self.users = users
        self.records = records


def consent_snapshot(*, loans=(), applications=()) -> ConsentSnapshot:
    from momcare_platform.core.patients.consents import granted_users  # noqa: PLC0415
    from momcare_platform.core.patients.models import PatientConsent  # noqa: PLC0415

    applications = [*applications, *(loan.application for loan in loans if loan.application_id)]
    user_ids = {loan.borrower_user_id for loan in loans if loan.borrower_kind == BandLoan.BORROWER_MOTHER}
    user_ids |= {a.applicant_user_id for a in applications if a.applicant_user_id}
    record_ids = {a.consent_record_id for a in applications if not a.applicant_user_id and a.consent_record_id}
    records: dict = {}
    if record_ids:
        with bypass_rls():
            records = dict(PatientConsent.objects.filter(pk__in=record_ids).values_list("id", "status"))
    return ConsentSnapshot(granted_users(user_ids, CONSENT_NGO_BAND_PROGRAMME), records)


def consents(user_id, snapshot: ConsentSnapshot | None = None) -> bool:
    if user_id is None:
        return False
    if snapshot is not None:
        return user_id in snapshot.users
    return has_consent(account(user_id), CONSENT_NGO_BAND_PROGRAMME)


def holder_visible(loan: BandLoan | None, snapshot: ConsentSnapshot | None = None) -> bool:
    """Her name is shown only while she consents to the band programme."""
    if loan is None:
        return False
    if loan.borrower_kind == BandLoan.BORROWER_MOTHER:
        return consents(loan.borrower_user_id, snapshot)
    if loan.application is not None:
        # A hospital's application for a patient with no app account: her name
        # rides on the loan, and her consent (recorded on her record) governs
        # it exactly as it does the application -- it was shown after she
        # withdrew it (12 Dec 2026).
        return applicant_visible(loan.application, snapshot)
    return True


# ── Inventory ───────────────────────────────────────────────────────────────


def _next_serials(ngo, quantity: int) -> list[str]:
    """``MCB-<NGO code>-0001`` onwards. Serials are unique across every band
    on the platform, so the highest existing number is read through the bypass
    (only serials with this NGO's own prefix, in any case: "mcb-rl-0001" beside a
    generated "MCB-RL-0001" made pairing ambiguous -- review batch 60)."""
    prefix = f"MCB-{ngo.band_code}-"
    with bypass_rls():
        existing = Device.objects.filter(serial_number__istartswith=prefix).values_list("serial_number", flat=True)
        numbers = [int(s[len(prefix) :]) for s in existing if s[len(prefix) :].isdigit()]
    start = max(numbers, default=0) + 1
    return [f"{prefix}{n:04d}" for n in range(start, start + quantity)]


@transaction.atomic
def add_bands(ngo, *, batch: str, by, quantity: int | None = None, serials: list[str] | None = None, model=None):
    """Register a batch of new bands, in stock. ``serials`` (as printed on the
    hardware) or ``quantity`` (serials generated)."""
    label = (batch or "").strip()
    if not label:
        raise BandError("Enter a batch label.", field="batch")
    if serials:
        cleaned = [s.strip() for s in serials if s and s.strip()]
        if len({s.upper() for s in cleaned}) != len(cleaned):
            raise BandError("A serial number appears twice in this batch.", field="serials")
        if not 1 <= len(cleaned) <= MAX_BATCH:
            raise BandError(f"Add 1 to {MAX_BATCH} bands at a time.", field="serials")
        with bypass_rls():
            # Case-insensitive like pairing (``serial_number__iexact``): "ab12"
            # beside "AB12" made a hospital's pair lookup ambiguous.
            taken = sorted(
                Device.objects.annotate(serial_upper=Upper("serial_number"))
                .filter(serial_upper__in=[s.upper() for s in cleaned])
                .values_list("serial_number", flat=True),
            )
        if taken:
            raise BandError(
                f"These serial numbers are already registered: {', '.join(taken)}.", "serial_taken", field="serials"
            )
    else:
        if not isinstance(quantity, int) or not 1 <= quantity <= MAX_BATCH:
            raise BandError(f"Quantity must be a whole number from 1 to {MAX_BATCH}.", field="quantity")
        cleaned = _next_serials(ngo, quantity)
    created = []
    try:
        for serial in cleaned:
            device = Device.objects.create(
                owner_ngo=ngo,
                organization=None,
                serial_number=serial,
                ngo_batch=label,
                ngo_status=Device.NGO_IN_STOCK,
                model=model,
            )
            _event(device, BandEvent.TYPE_ADDED, actor=by, note=f"Batch {label}")
            created.append(device)
    except IntegrityError as exc:
        raise BandError("A serial number was registered at the same moment. Try again.", "serial_taken") from exc
    return created


def _require(device: Device, allowed: tuple[str, ...], message: str) -> None:
    if device.ngo_status not in allowed:
        raise BandError(message, "invalid_transition")


def _locked(device: Device) -> Device:
    return Device.objects.select_for_update().get(pk=device.pk)


@transaction.atomic
def request_recall(device: Device, *, reason: str, by) -> Device:
    device = _locked(device)
    _require(device, (Device.NGO_DEPLOYED,), "Only a band in the field can be recalled.")
    note = (reason or "").strip() or "Recall requested"
    device.ngo_status = Device.NGO_RECALL_PENDING
    device.save(update_fields=["ngo_status", "updated_at"])
    loan = open_loan(device)
    if loan is not None:
        loan.recall_requested_at = timezone.now()
        loan.recall_reason = note
        loan.save(update_fields=["recall_requested_at", "recall_reason", "updated_at"])
        if loan.borrower_kind == BandLoan.BORROWER_MOTHER:
            _notify_user(
                loan.borrower_user_id,
                notification_type=Notification.TYPE_BAND_RECALL_REQUESTED,
                text=f"The NGO that lent you band {device.serial_number} has asked for it back. They will contact you.",
                target_kind=Notification.TARGET_DEVICE,
                target_id=device.pk,
            )
    _event(device, BandEvent.TYPE_RECALL_REQUESTED, actor=by, note=note)
    return device


@transaction.atomic
def mark_returned(device: Device, *, by, note: str = "") -> Device:
    """The band is physically back. The loan closes; if it was still on a
    pregnancy it comes off at once (her pairing ends with it -- she cannot be
    sending data from a band in the NGO's hands). Readings already stored stay
    with her hospital, untouched."""
    device = _locked(device)
    _require(device, IN_FIELD, "Only a band in the field can be marked returned.")
    loan = open_loan(device)
    now = timezone.now()
    # Clinical state: off any pregnancy. Plain column writes on the band's own
    # row (no read of the pregnancy, which this NGO session cannot see).
    device.assigned_pregnancy = None
    device.assigned_at = None
    device.paired_at = None
    if device.status == Device.STATUS_ASSIGNED:
        device.status = Device.STATUS_RETURNED
    device.loaned_organization = None
    device.ngo_status = Device.NGO_RETURNED
    device.save(
        update_fields=[
            "assigned_pregnancy",
            "assigned_at",
            "paired_at",
            "status",
            "loaned_organization",
            "ngo_status",
            "updated_at",
        ]
    )
    # Her open notices (no data, low battery) end with her, as in
    # ``unassign_device``: left open, the next wearer's own notices were never
    # opened. They are her hospital's rows, which this NGO session cannot see.
    with bypass_rls():
        DeviceEvent.objects.filter(device=device, event_type__in=DeviceEvent.NOTICE_TYPES, resolved_at=None).update(
            resolved_at=now
        )
    holder = ""
    if loan is not None:
        loan.returned_at = now
        loan.save(update_fields=["returned_at", "updated_at"])
        holder = loan.hospital_name if loan.borrower_kind == BandLoan.BORROWER_HOSPITAL else ""
    NgoTask.objects.filter(device=device, status__in=NgoTask.OPEN_STATUSES).exclude(
        task_type=NgoTask.TYPE_RETURN_DUE
    ).update(status=NgoTask.STATUS_CANCELLED, resolution_note="Band returned", updated_at=now)
    NgoTask.objects.filter(device=device, status__in=NgoTask.OPEN_STATUSES, task_type=NgoTask.TYPE_RETURN_DUE).update(
        status=NgoTask.STATUS_DONE, completed_at=now, resolution_note="Band returned", updated_at=now
    )
    _event(
        device,
        BandEvent.TYPE_RETURNED,
        actor=by,
        note=(note or "").strip() or (f"Returned by {holder}" if holder else "Returned"),
    )
    return device


@transaction.atomic
def restock(device: Device, *, by) -> Device:
    device = _locked(device)
    _require(device, (Device.NGO_RETURNED,), "Only a returned band can be restocked.")
    device.ngo_status = Device.NGO_IN_STOCK
    if device.status != Device.STATUS_ASSIGNED:
        device.status = Device.STATUS_IN_STOCK
    device.save(update_fields=["ngo_status", "status", "updated_at"])
    _event(device, BandEvent.TYPE_RESTOCKED, actor=by, note="Checked and returned to stock")
    return device


@transaction.atomic
def retire(device: Device, *, reason: str, by) -> Device:
    device = _locked(device)
    _require(device, (Device.NGO_IN_STOCK, Device.NGO_RETURNED), "Return the band before retiring it.")
    cleaned = (reason or "").strip()
    if not cleaned:
        raise BandError("Give a reason for retiring this band.", "reason_required", field="reason")
    device.ngo_status = Device.NGO_RETIRED
    device.save(update_fields=["ngo_status", "updated_at"])
    _event(device, BandEvent.TYPE_RETIRED, actor=by, note=cleaned)
    return device


def _approved_hospital(organization_id):
    """An approved, active hospital by id -- read through the bypass, since an
    NGO session cannot see hospital rows. Only its name leaves."""
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    with bypass_rls():
        return (
            Organization.objects.filter(pk=organization_id, status=Organization.STATUS_APPROVED, is_active=True)
            .only("id", "name")
            .first()
        )


@transaction.atomic
def lend_to_hospital(
    device: Device, *, organization_id, by, subsidy_level: str, due_back_on: date | None = None, note: str = ""
) -> BandLoan:
    device = _locked(device)
    _require(device, (Device.NGO_IN_STOCK,), "Only a band in stock can be lent.")
    if not device.is_active:
        raise BandError("This band is retired.", "band_not_in_stock")
    hospital = _approved_hospital(organization_id)
    if hospital is None:
        raise BandError("Hospital not found.", "hospital_not_found", status=404, field="organization")
    loan = BandLoan.objects.create(
        ngo_id=owner_of(device),
        device=device,
        borrower_kind=BandLoan.BORROWER_HOSPITAL,
        borrower_organization_id=hospital.pk,
        hospital_name=hospital.name,
        subsidy_level=subsidy_level,
        due_back_on=due_back_on,
        loaned_by=by,
    )
    device.loaned_organization_id = hospital.pk
    device.ngo_status = Device.NGO_DEPLOYED
    device.save(update_fields=["loaned_organization", "ngo_status", "updated_at"])
    _event(device, BandEvent.TYPE_LOANED, actor=by, note=(note or "").strip() or f"Lent to {hospital.name}")
    return loan


# ── Applications ────────────────────────────────────────────────────────────


def _notify_user(user_id, **message) -> None:
    """Her in-app notification. Her account is read through the bypass (an
    NGO session cannot see it); only the notification row is written."""
    if user_id is None:
        return
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is not None:
        notify([user], **message)


def _notify_applicant(application: BandApplication, text: str) -> None:
    _notify_user(
        application.applicant_user_id,
        notification_type=Notification.TYPE_BAND_APPLICATION_UPDATED,
        text=text,
        target_kind=Notification.TARGET_BAND_APPLICATION,
        target_id=application.pk,
    )


def _ngo_name(ngo_id) -> str:
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    with bypass_rls():
        return Ngo.objects.filter(pk=ngo_id).values_list("name", flat=True).first() or "The NGO"


@transaction.atomic
def decide_application(application: BandApplication, *, approve: bool, note: str, by) -> BandApplication:
    locked = BandApplication.objects.select_for_update().get(pk=application.pk)
    if locked.status != BandApplication.STATUS_PENDING:
        raise BandError(f"This application was already {locked.status}.", "already_decided")
    cleaned = (note or "").strip()
    if not approve and not cleaned:
        raise BandError("Give a reason for rejecting this application.", "reason_required", field="note")
    locked.status = BandApplication.STATUS_APPROVED if approve else BandApplication.STATUS_REJECTED
    locked.decision_note = cleaned
    locked.decided_at = timezone.now()
    locked.decided_by = by
    locked.save(update_fields=["status", "decision_note", "decided_at", "decided_by", "updated_at"])
    name = _ngo_name(locked.ngo_id)
    if approve:
        text = f"{name} approved your band application. They will let you know when your band is ready."
    else:
        text = f"{name} could not approve your band application: {cleaned}"
    _notify_applicant(locked, text[:255])
    return locked


@transaction.atomic
def allocate(
    application: BandApplication,
    *,
    by,
    device: Device | None = None,
    subsidy_level: str,
    due_back_on: date | None = None,
) -> BandLoan:
    """Give an approved applicant a band: the one named, or the next in stock.
    For her own application the loan is to her account (she pairs it from her
    app once enrolled -- D18); for a hospital's application of a patient with no
    app account, to that hospital."""
    locked = BandApplication.objects.select_for_update().get(pk=application.pk)
    if locked.status != BandApplication.STATUS_APPROVED:
        raise BandError("Approve the application before allocating a band.", "not_approved")
    if locked.allocated_device_id is not None:
        raise BandError("A band was already allocated to this application.", "already_allocated")
    if not applicant_visible(locked):
        raise BandError(
            "She has withdrawn her consent to the band programme, so a band cannot be allocated.",
            "consent_withdrawn",
        )
    stock = Device.objects.select_for_update().filter(
        owner_ngo_id=locked.ngo_id, ngo_status=Device.NGO_IN_STOCK, is_active=True
    )
    if device is not None:
        band = stock.filter(pk=device.pk).first()
        if band is None:
            raise BandError("That band is not in stock.", "band_not_in_stock", field="band")
    else:
        # skip_locked: a second allocation at the same moment waited on the
        # same first band, then found no row and answered "no stock".
        band = stock.order_by("serial_number").select_for_update(skip_locked=True).first()
        if band is None:
            raise BandError("No bands in stock to allocate.", "no_stock")
    now = timezone.now()
    if locked.applicant_user_id:
        loan = BandLoan.objects.create(
            ngo_id=locked.ngo_id,
            device=band,
            application=locked,
            borrower_kind=BandLoan.BORROWER_MOTHER,
            borrower_user_id=locked.applicant_user_id,
            holder_name=locked.applicant_name,
            hospital_name=locked.hospital_name,
            subsidy_level=subsidy_level,
            due_back_on=due_back_on,
            loaned_by=by,
        )
    else:
        assert locked.organization_id is not None  # noqa: S101 - a hospital application without her account
        loan = BandLoan.objects.create(
            ngo_id=locked.ngo_id,
            device=band,
            application=locked,
            borrower_kind=BandLoan.BORROWER_HOSPITAL,
            borrower_organization_id=locked.organization_id,
            holder_name=locked.applicant_name,
            hospital_name=locked.hospital_name,
            subsidy_level=subsidy_level,
            due_back_on=due_back_on,
            loaned_by=by,
        )
        band.loaned_organization_id = locked.organization_id
    band.ngo_status = Device.NGO_DEPLOYED
    band.save(update_fields=["ngo_status", "loaned_organization", "updated_at"])
    locked.allocated_device = band
    locked.allocated_at = now
    locked.save(update_fields=["allocated_device", "allocated_at", "updated_at"])
    _event(band, BandEvent.TYPE_ALLOCATED, actor=by, note="Allocated to an approved applicant")
    _notify_applicant(
        locked,
        f"Your band {band.serial_number} is ready. Once you are enrolled at a hospital, pair it in My Device.",
    )
    return loan


def _check_area_covered(ngo, admin1, admin2) -> None:
    from momcare_platform.core.ngo.services import covering_ngos  # noqa: PLC0415

    covered = covering_ngos(admin1_id=admin1.pk, admin2_id=admin2.pk if admin2 else None).filter(pk=ngo.pk).exists()
    if not covered:
        raise BandError("This NGO does not run its band programme in that area.", "area_not_covered", field="ngo")


def verified_ngo(ngo_id):
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    with bypass_rls():
        try:
            return Ngo.objects.filter(pk=ngo_id, status=Ngo.STATUS_VERIFIED).first()
        except ValueError, TypeError:
            return None


def _waiting() -> Q:
    """An application still in hand: pending, or approved with no band yet."""
    return Q(status=BandApplication.STATUS_PENDING) | Q(
        status=BandApplication.STATUS_APPROVED, allocated_device__isnull=True
    )


def submit_mother_application(
    user, *, ngo, admin1, admin2, country_code: str, note: str, consent: bool
) -> BandApplication:
    """Her app's "Apply for a Band" -- allowed before any hospital enrolment
    (D18). Recording her ``ngo_band_programme`` consent is part of the form:
    without it the NGO could not even see her name, so it is required."""
    if consent is not True:
        raise BandError(
            "Agree to share your name and area with the NGO to apply.", "consent_required", field="consent"
        )
    name = user.full_name
    if not name:
        raise BandError("Add your name to your profile before applying.", "profile_incomplete")
    with bypass_rls():
        _check_area_covered(ngo, admin1, admin2)
        # Her account row locked first: a double tap passed the check twice
        # and stored two applications (two bands could then be allocated).
        type(user).objects.select_for_update().filter(pk=user.pk).first()
        waiting = BandApplication.objects.filter(ngo=ngo, applicant_user=user).filter(_waiting())
        if waiting.exists():
            raise BandError("You already have an application waiting with this NGO.", "already_applied", status=409)
        consent_row, _changed = record_consent(
            purpose=CONSENT_NGO_BAND_PROGRAMME,
            status=CONSENT_GRANTED,
            recorded_by=user,
            recorded_via=CONSENT_VIA_PATIENT_APP,
            user=user,
            note="Apply for a Band",
        )
        application = BandApplication.objects.create(
            ngo=ngo,
            consent_record=consent_row,
            source=BandApplication.SOURCE_MOTHER_APP,
            applicant_user=user,
            applicant_name=name[:130],
            submitted_by=user,
            country_code=country_code,
            admin1=admin1,
            admin2=admin2,
            applicant_note=(note or "").strip()[:500],
        )
    _notify_ngo_of_application(application)
    return application


def _notify_ngo_of_application(application: BandApplication) -> None:
    """Phase 10B: the NGO's members hear about a new application in the
    portal (a mutable type: a member may mute it in their settings). No name
    in the text -- the list shows it, consent permitting."""
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        members = list(
            User.objects.filter(
                ngo_id=application.ngo_id,
                is_active=True,
                role__code__in=(settings.ROLE_NGO_ADMIN, settings.ROLE_NGO_COORDINATOR),
            )
        )
    source = "a hospital" if application.source == BandApplication.SOURCE_HOSPITAL else "a mother's app"
    notify(
        members,
        notification_type=Notification.TYPE_BAND_APPLICATION_RECEIVED,
        text=f"New band application from {source}.",
        target_kind=Notification.TARGET_BAND_APPLICATION,
        target_id=application.pk,
    )


def submit_hospital_application(
    organization, patient, *, ngo, by, note: str, consent_confirmed: bool
) -> BandApplication:
    """A hospital applies for one of its patients. Her consent must already be
    on record, or staff confirm she gave it now (recorded via staff, D22)."""
    from momcare_platform.core.patients.consents import current_state  # noqa: PLC0415

    if not has_consent(patient, CONSENT_NGO_BAND_PROGRAMME):
        if consent_confirmed is not True:
            raise BandError(
                "Record her consent to the NGO band programme first (she agrees to share her name and area).",
                "consent_required",
                field="consent_confirmed",
            )
        record_consent(
            purpose=CONSENT_NGO_BAND_PROGRAMME,
            status=CONSENT_GRANTED,
            recorded_by=by,
            recorded_via=CONSENT_VIA_STAFF,
            patient=patient,
            note="Band application by the hospital",
        )
    admin1 = patient.admin1 or patient.location.admin1
    admin2 = patient.admin2 if patient.admin1 else patient.location.admin2
    if admin1 is None:
        raise BandError(
            "Add her province / district (or the clinic's) before applying, so the NGO can route it.",
            "area_missing",
        )
    with bypass_rls():
        _check_area_covered(ngo, admin1, admin2)
        # Her record locked (two staff applying at once both passed the check),
        # and an approved application still waiting for its band counts: it
        # used to let a second one through, and she could be given two bands.
        type(patient).objects.select_for_update().filter(pk=patient.pk).first()
        waiting = BandApplication.objects.filter(ngo=ngo).filter(_waiting())
        waiting = (
            waiting.filter(applicant_user=patient.user)
            if patient.user_id
            else waiting.filter(organization=organization, applicant_name=patient.full_name[:130])
        )
        if waiting.exists():
            raise BandError("An application for her is already waiting with this NGO.", "already_applied", status=409)
    consent_row = current_state(patient)[CONSENT_NGO_BAND_PROGRAMME]
    application = BandApplication.objects.create(
        ngo=ngo,
        consent_record=consent_row,
        source=BandApplication.SOURCE_HOSPITAL,
        applicant_user_id=patient.user_id,
        applicant_name=patient.full_name[:130],
        organization=organization,
        hospital_name=organization.name,
        submitted_by=by,
        country_code=admin1.country_id,
        admin1=admin1,
        admin2=admin2,
        applicant_note=(note or "").strip()[:500],
    )
    _notify_ngo_of_application(application)
    return application


def applicant_visible(application: BandApplication, snapshot: ConsentSnapshot | None = None) -> bool:
    """Name and area go to the NGO only while she consents (D22): her
    account's current answer, or -- for a patient with no app account -- the
    consent row the hospital recorded on her record, read as it is *now* (a
    withdrawal updates that same row)."""
    if application.applicant_user_id:
        return consents(application.applicant_user_id, snapshot)
    if application.consent_record_id is None:
        return False
    if snapshot is not None:
        return snapshot.records.get(application.consent_record_id) == CONSENT_GRANTED
    from momcare_platform.core.patients.models import PatientConsent  # noqa: PLC0415

    with bypass_rls():
        status = (
            PatientConsent.objects.filter(pk=application.consent_record_id).values_list("status", flat=True).first()
        )
    return status == CONSENT_GRANTED


# ── Field tasks ─────────────────────────────────────────────────────────────


def generate_tasks(*, now: datetime | None = None) -> dict:
    """Open coordinator tasks for every NGO (idempotent: one open task per band
    and kind). Runs under the caller's bypass -- across every NGO, like
    ``escalate_alerts`` across every hospital. Counts only leave."""
    now = now or timezone.now()
    created = {NgoTask.TYPE_BAND_OFFLINE: 0, NgoTask.TYPE_LOW_BATTERY: 0, NgoTask.TYPE_RETURN_DUE: 0}

    def has_open(device_id, kind) -> bool:
        return NgoTask.objects.filter(device_id=device_id, task_type=kind, status__in=NgoTask.OPEN_STATUSES).exists()

    # A band that synced again since its task opened is no longer offline: the
    # task closes (left open, the coordinator chased a band that was fine, and
    # when it really went quiet later no new task opened -- one open per kind).
    NgoTask.objects.filter(
        task_type=NgoTask.TYPE_BAND_OFFLINE,
        status__in=NgoTask.OPEN_STATUSES,
        device__last_seen_at__gt=F("created_at"),
        device__last_seen_at__gte=now - OFFLINE_AFTER,
    ).update(
        status=NgoTask.STATUS_DONE,
        completed_at=now,
        resolution_note="The band synced again",
        updated_at=now,
    )
    quiet = (
        BandLoan.objects.filter(
            returned_at__isnull=True, device__ngo_status=Device.NGO_DEPLOYED, device__is_active=True
        )
        # Counted from the loan when the band has not synced since (batch 60).
        .annotate(seen=Greatest(Coalesce("device__last_seen_at", "loaned_at"), "loaned_at"))
        .filter(seen__lt=now - OFFLINE_AFTER)
        .select_related("device")
    )
    for loan in quiet:
        device = loan.device
        if has_open(device.pk, NgoTask.TYPE_BAND_OFFLINE):
            continue
        since = device.last_seen_at if device.last_seen_at and device.last_seen_at >= loan.loaned_at else None
        detail = (
            f"No sync since {since:%Y-%m-%d %H:%M} UTC." if since else "This band has never synced since it was lent."
        )
        NgoTask.objects.create(
            ngo_id=owner_of(device),
            task_type=NgoTask.TYPE_BAND_OFFLINE,
            device=device,
            loan=loan,
            title=f"Band {device.serial_number} is offline",
            detail=f"{detail} Check the band is worn, charged and near her phone.",
            due_at=now + OFFLINE_TASK_DUE,
        )
        created[NgoTask.TYPE_BAND_OFFLINE] += 1

    low = (
        DeviceEvent.objects.filter(
            # One filter call: the loan's two conditions must name the same loan row.
            Q(created_at__gte=F("device__band_loans__loaned_at")),
            event_type=DeviceEvent.TYPE_LOW_BATTERY,
            created_at__gte=now - LOW_BATTERY_WINDOW,
            device__owner_ngo__isnull=False,
            device__ngo_status=Device.NGO_DEPLOYED,
            # Only this loan's episodes, never the previous holder's (batch 60).
            device__band_loans__returned_at__isnull=True,
        )
        .values("device_id")
        .annotate(n=Count("pk"))
        .filter(n__gte=LOW_BATTERY_EPISODES)
    )
    for row in low:
        if has_open(row["device_id"], NgoTask.TYPE_LOW_BATTERY):
            continue
        device = Device.objects.get(pk=row["device_id"])
        NgoTask.objects.create(
            ngo_id=owner_of(device),
            task_type=NgoTask.TYPE_LOW_BATTERY,
            device=device,
            loan=open_loan(device),
            title=f"Band {device.serial_number}: battery repeatedly low",
            detail=f"{row['n']} low-battery episodes in 7 days. Check the charger and show how to charge it.",
            due_at=now + LOW_BATTERY_TASK_DUE,
        )
        created[NgoTask.TYPE_LOW_BATTERY] += 1

    due = BandLoan.objects.filter(
        returned_at__isnull=True, due_back_on__isnull=False, due_back_on__lte=(now + RETURN_DUE_AHEAD).date()
    ).select_related("device")
    for due_loan in due:
        if has_open(due_loan.device_id, NgoTask.TYPE_RETURN_DUE):
            continue
        assert due_loan.due_back_on is not None  # noqa: S101 - filtered above
        due_at = timezone.make_aware(datetime.combine(due_loan.due_back_on, datetime.min.time()).replace(hour=17))
        NgoTask.objects.create(
            ngo_id=due_loan.ngo_id,
            task_type=NgoTask.TYPE_RETURN_DUE,
            device=due_loan.device,
            loan=due_loan,
            title=f"Band {due_loan.device.serial_number} is due back on {due_loan.due_back_on:%d %b %Y}",
            detail="Arrange collection of the band.",
            due_at=due_at,
        )
        created[NgoTask.TYPE_RETURN_DUE] += 1
    created.update(generate_supply_and_training_tasks(now=now))
    return created


# Phase 22: a supply at or below its reorder level, and a training certificate
# expiring within the warning window. Product thresholds (the NGO's own
# reorder level; 30 days by default), stated in the design doc.
LOW_STOCK_TASK_DUE = timedelta(days=2)
CERTIFICATE_TASK_DUE = timedelta(days=1)


def _tell_ngo(ngo_id, task: NgoTask, kind: str) -> None:
    """The NGO's admins and coordinators hear of a new sweep task in their
    feed (mutable: the task list is the record either way)."""
    from momcare_platform.modules.pregnancy.emergencies.services import ngo_members  # noqa: PLC0415

    notify(
        ngo_members([ngo_id]),
        notification_type=kind,
        text=task.title[:255],
        target_kind=Notification.TARGET_TASK,
        target_id=task.pk,
    )


def generate_supply_and_training_tasks(*, now: datetime | None = None) -> dict:
    """Open one ``low_stock`` task per low supply item and one
    ``certification_expiring`` task per expiring certificate (idempotent: one
    open task per subject and kind), and close the ones whose cause is gone
    (restocked; renewed). Stock on hand and expiry are read live (design X9),
    across every NGO under the caller's bypass. Counts only leave."""
    from momcare_platform.modules.pregnancy.emergencies import rota  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies.models import TrainingRecord  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.supplies import services as supplies  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.supplies.models import SupplyItem  # noqa: PLC0415

    now = now or timezone.now()
    today = timezone.localdate(now)
    counts = {
        NgoTask.TYPE_LOW_STOCK: 0,
        NgoTask.TYPE_CERTIFICATION_EXPIRING: 0,
        "closed_restocked": 0,
        "closed_renewed": 0,
    }

    from momcare_platform.modules.pregnancy.supplies.models import StockMovement  # noqa: PLC0415

    # Review batch 62: a task a person closed (done, or cancelled) covers its
    # subject until the subject changes -- stock coming in, a certificate edited.
    # Only open tasks counted before, so "reorder placed" reopened every 15
    # minutes with a new notification to the whole NGO.
    closed_by_person = Q(status=NgoTask.STATUS_CANCELLED) | Q(status=NgoTask.STATUS_DONE, completed_by__isnull=False)
    low = list(supplies.low_stock(SupplyItem.objects.all()))
    taken = set(
        NgoTask.objects.filter(
            task_type=NgoTask.TYPE_LOW_STOCK, status__in=NgoTask.OPEN_STATUSES, supply_item__in=[i.pk for i in low]
        ).values_list("supply_item_id", flat=True)
    )
    latest_in = (
        StockMovement.objects.filter(item=OuterRef("supply_item"), change__gt=0)
        .order_by("-created_at")
        .values("created_at")[:1]
    )
    taken |= set(
        NgoTask.objects.filter(closed_by_person, task_type=NgoTask.TYPE_LOW_STOCK, supply_item__in=[i.pk for i in low])
        .annotate(latest_in=Subquery(latest_in))
        .filter(Q(latest_in__isnull=True) | Q(updated_at__gte=F("latest_in")))
        .values_list("supply_item_id", flat=True)
    )
    for item in low:
        if item.pk in taken:
            continue
        task = NgoTask.objects.create(
            ngo_id=item.ngo_id,
            task_type=NgoTask.TYPE_LOW_STOCK,
            supply_item=item,
            title=f"Reorder {item.name}: {item.on_hand} {item.unit}(s) left",
            detail=f"At or below its reorder level of {item.reorder_level}. Record the delivery when it arrives.",
            due_at=now + LOW_STOCK_TASK_DUE,
        )
        _tell_ngo(item.ngo_id, task, Notification.TYPE_LOW_STOCK)
        counts[NgoTask.TYPE_LOW_STOCK] += 1
    counts["closed_restocked"] = (
        NgoTask.objects.filter(
            task_type=NgoTask.TYPE_LOW_STOCK, status__in=NgoTask.OPEN_STATUSES, supply_item__is_active=True
        )
        .exclude(supply_item__in=[i.pk for i in low])
        .update(
            status=NgoTask.STATUS_DONE,
            completed_at=now,
            resolution_note="Restocked above the reorder level",
            updated_at=now,
        )
    )

    due = list(rota.expiring(TrainingRecord.objects.all(), today=today).select_related("crew_member", "user"))
    taken = set(
        NgoTask.objects.filter(
            task_type=NgoTask.TYPE_CERTIFICATION_EXPIRING,
            status__in=NgoTask.OPEN_STATUSES,
            training_record__in=[r.pk for r in due],
        ).values_list("training_record_id", flat=True)
    )
    taken |= set(
        NgoTask.objects.filter(
            closed_by_person,
            task_type=NgoTask.TYPE_CERTIFICATION_EXPIRING,
            training_record__in=[r.pk for r in due],
            updated_at__gte=F("training_record__updated_at"),
        ).values_list("training_record_id", flat=True)
    )
    for record in due:
        if record.pk in taken:
            continue
        assert record.expires_on is not None  # noqa: S101 - filtered above
        expired = record.expires_on < today
        when = f"expired on {record.expires_on:%d %b %Y}" if expired else f"expires on {record.expires_on:%d %b %Y}"
        expiry_moment = timezone.make_aware(datetime.combine(record.expires_on, datetime.min.time()).replace(hour=9))
        task = NgoTask.objects.create(
            ngo_id=record.ngo_id,
            task_type=NgoTask.TYPE_CERTIFICATION_EXPIRING,
            training_record=record,
            title=f"{rota.holder_name(record)}: {record.course} {when}"[:200],
            detail="Arrange the refresher and record the new certificate (its new expiry date).",
            due_at=now + CERTIFICATE_TASK_DUE if expired else max(expiry_moment, now + CERTIFICATE_TASK_DUE),
        )
        _tell_ngo(record.ngo_id, task, Notification.TYPE_CERTIFICATION_EXPIRING)
        counts[NgoTask.TYPE_CERTIFICATION_EXPIRING] += 1
    gone = NgoTask.objects.filter(
        task_type=NgoTask.TYPE_CERTIFICATION_EXPIRING, status__in=NgoTask.OPEN_STATUSES
    ).exclude(training_record__in=[r.pk for r in due])
    # A holder who left drops out of ``expiring`` too: never "renewed" (batch 62).
    left = Q(training_record__crew_member__is_active=False) | Q(training_record__user__is_active=False)
    gone.filter(left).update(status=NgoTask.STATUS_CANCELLED, resolution_note="The holder has left", updated_at=now)
    counts["closed_renewed"] = gone.exclude(left).update(
        status=NgoTask.STATUS_DONE,
        completed_at=now,
        resolution_note="Certificate renewed",
        updated_at=now,
    )
    return counts


TASK_UPDATABLE_STATUSES = (NgoTask.STATUS_OPEN, NgoTask.STATUS_IN_PROGRESS, NgoTask.STATUS_CANCELLED)


def can_work_task(user, task: NgoTask) -> bool:
    """An admin works any task; a coordinator an unassigned one or their own."""
    if user.role_code == settings.ROLE_NGO_ADMIN:
        return True
    return task.assigned_to_id in (None, user.pk)


@transaction.atomic
def complete_task(task: NgoTask, *, by, note: str = "") -> NgoTask:
    locked = NgoTask.objects.select_for_update().get(pk=task.pk)
    if locked.status not in NgoTask.OPEN_STATUSES:
        raise BandError("This task is already closed.", "already_closed")
    locked.status = NgoTask.STATUS_DONE
    locked.completed_at = timezone.now()
    locked.completed_by = by
    locked.resolution_note = (note or "").strip()
    locked.save(update_fields=["status", "completed_at", "completed_by", "resolution_note", "updated_at"])
    return locked
