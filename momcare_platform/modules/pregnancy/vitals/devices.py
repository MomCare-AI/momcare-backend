"""Band lifecycle: pairing from her app, status pings, staff status changes,
the "no data" check and coverage (Phase 5).

Ownership (D18): a band has exactly one owner -- the hospital that registered
it (``Device.organization``) or, since Phase 10A, an NGO (``Device.owner_ngo``).
An NGO band on loan to her is paired here like any other, once she is enrolled
at a hospital (D18: the band sends data only after enrolment); her hospital
then sees it through its pregnancy (the ``monitoring_device`` policy's wearer
clause), and the NGO sees only its battery and last sync.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.db.models.functions import Greatest, TruncDate, TruncMonth
from django.utils import timezone

from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent, VitalReading
from momcare_platform.modules.pregnancy.vitals.services import MonitoringError, assign_device, unassign_device

logger = logging.getLogger(__name__)

# Product thresholds from the roadmap (MC-007), not clinical lines.
LOW_BATTERY_PCT = 20
OFFLINE_AFTER = timedelta(hours=4)

# A band she can claim: on the shelf, or handed back. Faulty and lost bands
# are not offered, and an assigned one only to the pregnancy wearing it.
PAIRABLE_STATUSES = (Device.STATUS_IN_STOCK, Device.STATUS_RETURNED)

# What staff may set through POST /api/devices/<id>/status/. "assigned" is
# not here: that goes through the assign endpoint, which checks the pregnancy.
STAFF_SETTABLE_STATUSES = (
    Device.STATUS_IN_STOCK,
    Device.STATUS_RETURNED,
    Device.STATUS_FAULTY,
    Device.STATUS_LOST,
)

LOW_BATTERY_MESSAGE = "Your band's battery is low. Please charge it so your readings keep reaching your care team."
OFFLINE_MESSAGE = (
    "We have not received readings from your band for over 4 hours. "
    "Please check it is on your wrist, charged and near your phone."
)
UNVERIFIED_WARNING = (
    "This band model has not been clinically validated. Its readings still reach your care team, "
    "marked as from an unverified device."
)
# Phase 15: the model is validated, but not on the firmware this band runs.
UNVERIFIED_FIRMWARE_WARNING = (
    "This band's software version has not been validated. Its readings still reach your care team, "
    "marked as from an unverified device. Updating the band may fix this."
)

# The version fields her app may report (Phase 15), payload key -> Device column.
VERSION_FIELDS = ("firmware", "hardware_version", "app_version")


def unverified_warning(device: Device | None) -> str | None:
    """The sentence her app shows under the band, or None when it is verified."""
    if device is None:
        return None
    reason = device.unverified_reason
    if reason is None:
        return None
    if reason == Device.UNVERIFIED_FIRMWARE_NOT_VALIDATED:
        return UNVERIFIED_FIRMWARE_WARNING
    return UNVERIFIED_WARNING


def record_versions(device: Device, versions: dict, *, actor=None) -> bool:
    """Store what her app reports about the band's firmware, hardware revision
    and its own version (Phase 15). Only keys present are changed (a ping
    that omits ``app_version`` does not blank it). A real change writes one
    ``version_changed`` DeviceEvent with the old and new values, so the band's
    firmware history is on record -- the approved-model list is per firmware,
    and a reading is only as verified as the firmware that produced it.

    Returns True when anything changed. The caller holds the transaction.
    """
    reported = {key: (versions[key] or "").strip() for key in VERSION_FIELDS if key in versions}
    if not reported:
        return False
    before = {key: getattr(device, key) for key in VERSION_FIELDS}
    previous_report_at = device.versions_reported_at
    changed = {key: value for key, value in reported.items() if before[key] != value}
    device.versions_reported_at = timezone.now()
    fields = ["versions_reported_at", "updated_at"]
    for key, value in changed.items():
        setattr(device, key, value)
        fields.append(key)
    device.save(update_fields=fields)
    if changed:
        _event(
            device,
            DeviceEvent.TYPE_VERSION_CHANGED,
            pregnancy=device.assigned_pregnancy,
            detail={
                "from": {key: before[key] for key in changed},
                "to": changed,
                "verified": device.is_verified,
                # When the old versions were last confirmed (batch 62): a window
                # that started before it was made by the old firmware.
                "previous_report_at": previous_report_at.isoformat() if previous_report_at else None,
            },
            actor=actor,
        )
    return bool(changed)


def hospital_devices(queryset, organization_id):
    """The bands a hospital works with: its own, NGO bands lent to it, and an
    NGO band on one of its pregnancies (Phase 10A). The same three clauses as
    the ``monitoring_device`` RLS policy, applied first in the application."""
    if organization_id is None:
        return queryset.none()
    return queryset.filter(
        Q(organization_id=organization_id)
        | Q(loaned_organization_id=organization_id)
        | Q(assigned_pregnancy__patient__location__organization_id=organization_id)
    )


def active_pregnancy_for(user, *, queryset) -> Pregnancy | None:
    """Her active pregnancy at her hospital (D18: enrolment required).

    ``queryset`` arrives already scoped to her hospital (the view's scoping
    mixin); this narrows it to her own record, so nothing here can reach
    another woman's pregnancy.
    """
    return (
        queryset.filter(
            patient__user=user,
            patient__is_active=True,
            status=Pregnancy.STATUS_ACTIVE,
        )
        .select_related("patient", "patient__location")
        .first()
    )


def device_for_pregnancy(pregnancy: Pregnancy) -> Device | None:
    return (
        Device.objects.filter(assigned_pregnancy=pregnancy, status=Device.STATUS_ASSIGNED)
        .select_related("model")
        .first()
    )


def _event(device: Device, event_type: str, *, pregnancy=None, message="", detail=None, actor=None) -> DeviceEvent:
    organization_id = device.organization_id
    if organization_id is None:
        # An NGO band: the event belongs to the hospital it is on (her
        # pregnancy's), else the hospital it is lent to. Never the NGO's: these
        # are her app's notices and her care team's history.
        organization_id = (
            pregnancy.patient.location.organization_id if pregnancy is not None else device.event_organization_id
        )
    return DeviceEvent.objects.create(
        organization_id=organization_id,
        device=device,
        pregnancy=pregnancy,
        event_type=event_type,
        message=message,
        detail=detail or {},
        actor=actor,
    )


@transaction.atomic
def pair_device(*, pregnancy: Pregnancy, serial_number: str, actor, versions: dict | None = None) -> Device:
    """Her app claims a band by its serial number.

    The band must be registered by her own hospital and either already
    assigned to this pregnancy (the hospital handed it over) or on the shelf.
    One active band per pregnancy: a different band already on her pregnancy
    must be unpaired first. Every failure that could reveal another woman's
    band is the same "not available" answer.
    """
    serial = (serial_number or "").strip()
    organization_id = pregnancy.patient.location.organization_id
    device = (
        Device.objects.select_for_update()
        .filter(
            Q(organization_id=organization_id) | Q(loaned_organization_id=organization_id),
            serial_number__iexact=serial,
            is_active=True,
        )
        .first()
    )
    if device is None:
        device = _ngo_band_on_loan_to(pregnancy, serial)
    if device is None or not (
        device.assigned_pregnancy_id == pregnancy.id
        if device.status == Device.STATUS_ASSIGNED
        else device.status in PAIRABLE_STATUSES
    ):
        raise LookupError("No band with this serial number is available at your hospital.")

    current = device_for_pregnancy(pregnancy)
    if current is not None and current.pk != device.pk:
        raise MonitoringError(
            f"Band {current.serial_number} is already paired with your pregnancy. Unpair it first.",
        )
    if device.status != Device.STATUS_ASSIGNED:
        assign_device(device=device, pregnancy=pregnancy)
    if device.paired_at is None:
        device.paired_at = timezone.now()
        device.save(update_fields=["paired_at", "updated_at"])
        _event(device, DeviceEvent.TYPE_PAIRED, pregnancy=pregnancy, actor=actor)
    if versions:
        record_versions(device, versions, actor=actor)
    return device


def _ngo_band_on_loan_to(pregnancy: Pregnancy, serial: str) -> Device | None:
    """An NGO band the NGO lent to *her* (an open loan to her account), out of
    the box: still unassigned, so no hospital session can see it yet. Looked up
    under the bypass by its serial *and* her own account, so it can never reach
    another woman's band or one the NGO has not lent to her (Phase 10A)."""
    from django.apps import apps  # noqa: PLC0415

    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    if pregnancy.patient.user_id is None:
        return None
    band_loan = apps.get_model("bands", "BandLoan")
    with bypass_rls():
        loan = (
            band_loan.objects.select_related("device")
            .filter(
                device__serial_number__iexact=serial,
                device__owner_ngo__isnull=False,
                device__is_active=True,
                device__ngo_status=Device.NGO_DEPLOYED,
                borrower_user_id=pregnancy.patient.user_id,
                returned_at__isnull=True,
            )
            .first()
        )
        if loan is None:
            return None
        device = Device.objects.select_for_update().get(pk=loan.device_id)
        if device.status == Device.STATUS_ASSIGNED and device.assigned_pregnancy_id == pregnancy.id:
            # Already on her pregnancy: a retried pair (lost response, new phone,
            # a version report) is the same answer, as for a hospital band
            # (review batch 44: it was a 404).
            return device
        if device.status not in PAIRABLE_STATUSES:
            return None
        # Assigned under the same bypass: until it is on her pregnancy, her
        # hospital's session cannot see (and so cannot update) the row.
        assign_device(device=device, pregnancy=pregnancy)
    return device


@transaction.atomic
def unpair_device(*, device: Device, actor) -> Device:
    """She releases the band from her app (lost phone, swapping bands).

    The band leaves her pregnancy as "returned" -- with the hospital to check
    in -- and can be paired again. Readings already stored are untouched.
    """
    pregnancy = device.assigned_pregnancy
    unassign_device(device=device, status=Device.STATUS_RETURNED)
    _event(device, DeviceEvent.TYPE_UNPAIRED, pregnancy=pregnancy, actor=actor)
    _resolve_notices(device)
    return device


@transaction.atomic
def take_back_by_staff(*, pregnancy: Pregnancy, actor) -> Device | None:
    """Staff take her band back (``DELETE /api/pregnancies/{id}/device/``).
    Locked like the assign beside it, and one ``unpaired`` history row like
    her own unpair (review batch 44: the staff path wrote none, so the band's
    history could not say who had it until when). None = she wears none."""
    device = (
        Device.objects.select_for_update(of=("self",))
        .filter(assigned_pregnancy=pregnancy, status=Device.STATUS_ASSIGNED)
        .first()
    )
    if device is None:
        return None
    unassign_device(device=device)
    _event(device, DeviceEvent.TYPE_UNPAIRED, pregnancy=pregnancy, actor=actor)
    _resolve_notices(device)
    return device


def _resolve_notices(device: Device, event_type: str | None = None) -> None:
    notices = DeviceEvent.objects.filter(device=device, event_type__in=DeviceEvent.NOTICE_TYPES, resolved_at=None)
    if event_type:
        notices = notices.filter(event_type=event_type)
    notices.update(resolved_at=timezone.now())


@transaction.atomic
def record_status(
    *,
    device: Device,
    battery_pct: int,
    firmware: str | None = None,
    connected: bool | None,
    versions: dict | None = None,
    actor=None,
) -> Device:
    """A status ping from her phone. Battery below 20% opens one low-battery
    notice for her (not one per ping); charging past it resolves the notice.
    Versions (Phase 15) go through ``record_versions`` (history on change)."""
    now = timezone.now()
    # Review batch 51: two pings at once both found no open notice and both
    # opened one (two notifications). The band's row serialises them.
    Device.objects.select_for_update(of=("self",)).filter(pk=device.pk).first()
    versions = dict(versions or {})
    if firmware is not None:
        versions.setdefault("firmware", firmware)
    record_versions(device, versions, actor=actor)
    device.battery_pct = battery_pct
    device.last_seen_at = now
    fields = ["battery_pct", "last_seen_at", "updated_at"]
    if connected is not None:
        device.connection_status = Device.CONNECTION_CONNECTED if connected else Device.CONNECTION_DISCONNECTED
        fields.append("connection_status")
    device.save(update_fields=fields)

    open_notice = DeviceEvent.objects.filter(
        device=device,
        event_type=DeviceEvent.TYPE_LOW_BATTERY,
        resolved_at=None,
    ).exists()
    if battery_pct < LOW_BATTERY_PCT and not open_notice:
        _event(
            device,
            DeviceEvent.TYPE_LOW_BATTERY,
            pregnancy=device.assigned_pregnancy,
            message=LOW_BATTERY_MESSAGE,
            detail={"battery_pct": battery_pct},
        )
        # Phase 7: the open DeviceEvent is the condition (my-device's
        # ``notices``); this is the one heads-up in her notification feed.
        if device.assigned_pregnancy is not None:
            notify(
                recipients.patient_user(device.assigned_pregnancy.patient),
                notification_type=Notification.TYPE_DEVICE_LOW_BATTERY,
                text=LOW_BATTERY_MESSAGE,
                target_kind=Notification.TARGET_DEVICE,
                target_id=device.pk,
            )
    elif battery_pct >= LOW_BATTERY_PCT and open_notice:
        _resolve_notices(device, DeviceEvent.TYPE_LOW_BATTERY)
    return device


@transaction.atomic
def set_device_status(*, device: Device, status: str, actor, reason: str = "") -> Device:
    """Staff mark a band faulty, lost, returned or back in stock.

    A worn band marked faulty/lost/returned comes off the pregnancy at once
    (its pairing ends with it); readings already stored are untouched.
    """
    if device.owner_ngo_id is not None:
        # The NGO runs an NGO band's lifecycle (Phase 10A); the hospital can
        # still take it off a pregnancy (unassign), which ends her pairing.
        raise MonitoringError("This band belongs to an NGO, which manages its status. Unassign it instead.")
    if status not in STAFF_SETTABLE_STATUSES:
        raise MonitoringError(
            f"status must be one of {list(STAFF_SETTABLE_STATUSES)}. Assign a band through the pregnancy.",
        )
    previous = device.status
    pregnancy = device.assigned_pregnancy
    if status == Device.STATUS_IN_STOCK and previous == Device.STATUS_ASSIGNED:
        raise MonitoringError("This band is being worn. Unassign it, or mark it returned, faulty or lost.")
    if previous == Device.STATUS_ASSIGNED:
        unassign_device(device=device, status=status)
        _resolve_notices(device)
    else:
        device.status = status
        device.save(update_fields=["status", "updated_at"])
    _event(
        device,
        DeviceEvent.TYPE_STATUS_CHANGED,
        pregnancy=pregnancy,
        detail={"from": previous, "to": status, "reason": reason},
        actor=actor,
    )
    return device


def open_notices(device: Device | None, pregnancy: Pregnancy | None):
    if device is None or pregnancy is None:
        return DeviceEvent.objects.none()
    return DeviceEvent.objects.filter(
        device=device,
        pregnancy=pregnancy,
        event_type__in=DeviceEvent.NOTICE_TYPES,
        resolved_at=None,
    ).order_by("-created_at")


def check_device_offline(*, now: datetime | None = None) -> int:
    """Open a "no data" notice for every paired band silent for over 4 hours.

    One notice per silence: the open ``DeviceEvent`` (her my-device
    ``notices``; data arriving resolves it) plus one notification each for her
    and her care team (Phase 7).
    Idempotent: a band with an open notice is skipped, so running this every
    few minutes, or from both the cron and beat, says it once. The caller
    provides the cross-tenant scope (``bypass_rls``), as for escalation.
    """
    now = now or timezone.now()
    cutoff = now - OFFLINE_AFTER
    silent = (
        Device.objects.filter(
            status=Device.STATUS_ASSIGNED,
            paired_at__isnull=False,
            assigned_pregnancy__status=Pregnancy.STATUS_ACTIVE,
        )
        # Greatest, not Coalesce (review batch 44): a band returned and paired
        # again kept the previous wearer's (or her own old) last_data_at, so a
        # new pairing read as hours of silence at the next sweep. Postgres
        # GREATEST ignores NULLs.
        .annotate(last=Greatest("last_data_at", "paired_at"))
        .filter(last__lt=cutoff)
        # One subquery, one event: exclude() with two lookups across the
        # relation matched them on DIFFERENT events (a resolved offline notice
        # + the open "paired" row), so a band's second silence was never said.
        .exclude(
            Exists(
                DeviceEvent.objects.filter(
                    device=OuterRef("pk"), event_type=DeviceEvent.TYPE_OFFLINE, resolved_at__isnull=True
                )
            )
        )
        .select_related("assigned_pregnancy__patient")
    )
    opened = 0
    for device in silent:
        try:
            if not _open_offline_notice(device):
                continue
        except Exception:
            # One band's failure must not roll back every other notice of the run.
            logger.exception("Offline notice for band %s failed; the sweep goes on", device.pk)
            continue
        opened += 1
    return opened


def _open_offline_notice(device) -> bool:
    with transaction.atomic():
        # Locked and checked again (review batch 51): the cron and the beat
        # sweep running together both opened one, and data arriving between
        # the sweep's read and here meant the band was no longer silent.
        locked = Device.objects.select_for_update(of=("self",)).filter(pk=device.pk).first()
        if (
            locked is None
            or locked.assigned_pregnancy_id != device.assigned_pregnancy_id
            or DeviceEvent.objects.filter(
                device=device, event_type=DeviceEvent.TYPE_OFFLINE, resolved_at__isnull=True
            ).exists()
            or max(filter(None, (locked.last_data_at, locked.paired_at)), default=None)
            != max(filter(None, (device.last_data_at, device.paired_at)), default=None)
        ):
            return False
        pregnancy = device.assigned_pregnancy
        assert pregnancy is not None  # filtered on assigned_pregnancy__status above
        assert device.paired_at is not None
        patient = pregnancy.patient
        _event(
            device,
            DeviceEvent.TYPE_OFFLINE,
            pregnancy=pregnancy,
            message=OFFLINE_MESSAGE,
            detail={"last_data_at": max(filter(None, (device.last_data_at, device.paired_at))).isoformat()},
        )
        # Phase 7: per person -- her, and her care team (else the admins).
        notify(
            recipients.patient_user(patient),
            notification_type=Notification.TYPE_DEVICE_OFFLINE,
            text=OFFLINE_MESSAGE,
            target_kind=Notification.TARGET_DEVICE,
            target_id=device.pk,
        )
        notify(
            recipients.care_team(pregnancy),
            notification_type=Notification.TYPE_DEVICE_OFFLINE,
            text=f"No band data from {patient.full_name} for over 4 hours (band {device.serial_number}).",
            target_kind=Notification.TARGET_PATIENT,
            target_id=patient.pk,
        )
    return True


def coverage_by_month(device: Device, *, months: int, tzinfo, organization_id=None) -> list[dict]:
    """Days per month on which this band delivered at least one measured
    window, newest month first, for the last ``months`` calendar months."""
    now_local = timezone.localtime(timezone.now(), timezone=tzinfo)
    first = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    for _ in range(months - 1):
        first = (first - timedelta(days=1)).replace(day=1)
    readings = VitalReading.objects.filter(device=device, source=VitalReading.SOURCE_DEVICE, recorded_at__gte=first)
    if organization_id is not None:
        readings = readings.filter(organization_id=organization_id)  # this hospital's wearers only
    rows = (
        readings.exclude(window_quality=VitalReading.QUALITY_EMPTY)
        .annotate(month=TruncMonth("recorded_at", tzinfo=tzinfo), day=TruncDate("recorded_at", tzinfo=tzinfo))
        .values("month")
        .annotate(reading_days=Count("day", distinct=True), windows=Count("id"))
    )
    by_month = {row["month"].strftime("%Y-%m"): row for row in rows}
    out = []
    cursor = now_local.replace(day=1)
    for _ in range(months):
        key = cursor.strftime("%Y-%m")
        row = by_month.get(key)
        out.append(
            {
                "month": key,
                "reading_days": row["reading_days"] if row else 0,
                "windows": row["windows"] if row else 0,
            },
        )
        cursor = (cursor - timedelta(days=1)).replace(day=1)
    return out


def device_timezone(device: Device):
    """Where "a day" is counted: the wearer's clinic, else the hospital's
    first location, else the project default."""
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415

    if device.assigned_pregnancy is not None:
        return device.assigned_pregnancy.patient.location.timezone
    location = Location.objects.filter(organization_id=device.event_organization_id).order_by("created_at").first()
    if location is not None:
        return location.timezone
    return timezone.get_default_timezone()
