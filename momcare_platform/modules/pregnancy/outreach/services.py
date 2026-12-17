"""Camps, programmes, beneficiaries and de-identified reports (Phase 10B)."""

from __future__ import annotations

import math
import statistics
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from momcare_platform.modules.pregnancy.outreach.models import Beneficiary, HealthCamp, Programme

# Small-cell suppression (builder's call): a count of 1-4 people is shown as
# "<5", and a response-time figure is given only over 5 or more cases, so a
# report shared with a funder cannot single out one woman. Zero is shown: it
# describes nobody. Equipment counts (bands) are not about people and are not
# suppressed.
SUPPRESS_BELOW = 5
SUPPRESSED = "<5"
MAX_REPORT_DAYS = 366


class OutreachError(Exception):
    def __init__(self, message: str, code: str = "invalid", status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


# ── Camps ───────────────────────────────────────────────────────────────────


@transaction.atomic
def complete_camp(camp: HealthCamp, *, actual_attendance: int, note: str = "") -> HealthCamp:
    camp = HealthCamp.objects.select_for_update().get(pk=camp.pk)
    if camp.status != HealthCamp.STATUS_SCHEDULED:
        raise OutreachError(f"This camp is already {camp.status}.", "invalid_transition")
    if camp.starts_at > timezone.now():
        raise OutreachError("A camp can be marked held only once it has started.", "not_started")
    camp.status = HealthCamp.STATUS_COMPLETED
    camp.actual_attendance = actual_attendance
    camp.status_note = (note or "").strip()[:500]
    camp.save(update_fields=["status", "actual_attendance", "status_note", "updated_at"])
    return camp


@transaction.atomic
def cancel_camp(camp: HealthCamp, *, reason: str) -> HealthCamp:
    camp = HealthCamp.objects.select_for_update().get(pk=camp.pk)
    if camp.status != HealthCamp.STATUS_SCHEDULED:
        raise OutreachError(f"This camp is already {camp.status}.", "invalid_transition")
    cleaned = (reason or "").strip()
    if not cleaned:
        raise OutreachError("Give a reason for cancelling the camp.", "reason_required", field="reason")
    camp.status = HealthCamp.STATUS_CANCELLED
    camp.status_note = cleaned[:500]
    camp.save(update_fields=["status", "status_note", "updated_at"])
    return camp


def distance_km(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance (haversine, mean Earth radius 6371 km)."""
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp, dl = p2 - p1, math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


# ── Programmes and beneficiaries ────────────────────────────────────────────


@transaction.atomic
def close_programme(programme: Programme) -> Programme:
    programme = Programme.objects.select_for_update().get(pk=programme.pk)
    if programme.status != Programme.STATUS_ACTIVE:
        raise OutreachError("This programme is already closed.", "already_closed")
    programme.status = Programme.STATUS_CLOSED
    programme.closed_at = timezone.now()
    programme.save(update_fields=["status", "closed_at", "updated_at"])
    return programme


@transaction.atomic
def enrol(programme: Programme, application, *, by, eligibility: str, notes: str) -> Beneficiary:
    """Enrol a mother from her approved band application. Her consent to the
    NGO band programme must still be granted (read live, D22): without it the
    NGO may not even see her name."""
    from momcare_platform.modules.pregnancy.bands.models import BandApplication  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.bands.services import applicant_visible  # noqa: PLC0415

    if programme.status != Programme.STATUS_ACTIVE:
        raise OutreachError("This programme is closed.", "programme_closed", field="programme")
    if application.status != BandApplication.STATUS_APPROVED:
        raise OutreachError("Approve her band application first.", "not_approved", field="band_application")
    if not applicant_visible(application):
        raise OutreachError(
            "She has not agreed (or no longer agrees) to the NGO band programme, so she cannot be enrolled.",
            "consent_withdrawn",
            field="band_application",
        )
    taken = Beneficiary.objects.filter(
        programme=programme, band_application=application, exited_at__isnull=True
    ).exists()
    if taken:
        raise OutreachError("She is already enrolled in this programme.", "already_enrolled", status=409)
    return Beneficiary.objects.create(
        ngo_id=programme.ngo_id,
        programme=programme,
        band_application=application,
        name=application.applicant_name,
        country_code=application.country_code,
        admin1=application.admin1,
        admin2=application.admin2,
        eligibility=eligibility,
        eligibility_notes=(notes or "").strip()[:500],
        enrolled_by=by,
    )


@transaction.atomic
def exit_beneficiary(beneficiary: Beneficiary, *, reason: str) -> Beneficiary:
    beneficiary = Beneficiary.objects.select_for_update().get(pk=beneficiary.pk)
    if beneficiary.exited_at is not None:
        raise OutreachError("She has already left this programme.", "already_exited")
    beneficiary.exited_at = timezone.now()
    beneficiary.exit_reason = (reason or "").strip()[:500]
    beneficiary.save(update_fields=["exited_at", "exit_reason", "updated_at"])
    return beneficiary


def bands_held(application_ids) -> dict:
    """``band_held`` for a whole list page in one query: application id ->
    serial of the newest open loan (the order ``band_held`` reads first)."""
    from momcare_platform.modules.pregnancy.bands.models import BandLoan  # noqa: PLC0415

    held: dict = {}
    rows = (
        BandLoan.objects.filter(application_id__in=set(application_ids), returned_at__isnull=True)
        .order_by("-loaned_at")
        .values_list("application_id", "device__serial_number")
    )
    for application_id, serial in rows:
        held.setdefault(application_id, serial)
    return held


def band_held(beneficiary: Beneficiary, held: dict | None = None) -> str | None:
    """The serial of the band she holds now (an open loan from her
    application), else None. Serial only: no reading, no battery history.
    ``held`` is a page's ``bands_held`` answer, when the caller read it."""
    from momcare_platform.modules.pregnancy.bands.models import BandLoan  # noqa: PLC0415

    if held is not None:
        return held.get(beneficiary.band_application_id)
    loan = (
        BandLoan.objects.filter(application_id=beneficiary.band_application_id, returned_at__isnull=True)
        .select_related("device")
        .first()
    )
    return loan.device.serial_number if loan is not None else None


# ── Reports ─────────────────────────────────────────────────────────────────


def people(count: int) -> int | str:
    """A count of people, with small cells suppressed."""
    return SUPPRESSED if 0 < count < SUPPRESS_BELOW else count


def period(start: date | None, end: date | None) -> tuple[datetime, datetime, date, date]:
    today = timezone.localdate()
    end = end or today
    start = start or (end - timedelta(days=29))
    if start > end:
        raise OutreachError("The start date is after the end date.", field="from")
    if (end - start).days > MAX_REPORT_DAYS:
        raise OutreachError(f"Choose a period of at most {MAX_REPORT_DAYS} days.", field="from")
    tz = timezone.get_current_timezone()
    return (
        datetime.combine(start, time.min, tzinfo=tz),
        datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz),
        start,
        end,
    )


def _minutes(values: list[int]) -> dict:
    """Median and mean in minutes, only over enough cases to be anonymous."""
    if len(values) < SUPPRESS_BELOW:
        return {"cases": people(len(values)), "median_minutes": None, "mean_minutes": None, "suppressed": bool(values)}
    return {
        "cases": len(values),
        "median_minutes": round(statistics.median(values) / 60, 1),
        "mean_minutes": round(statistics.fmean(values) / 60, 1),
        "suppressed": False,
    }


def build_report(ngo_id, *, start: date | None = None, end: date | None = None) -> dict:
    """De-identified aggregates for one NGO and period. Counts only: no name,
    phone, account, case or band id appears anywhere in the result."""
    from momcare_platform.modules.pregnancy.bands import services as band_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.bands.models import BandApplication, BandLoan  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies.models import (  # noqa: PLC0415
        EmergencyCase,
        EmergencyOffer,
    )
    from momcare_platform.modules.pregnancy.vitals.models import Device  # noqa: PLC0415

    since, until, start_day, end_day = period(start, end)
    now = timezone.now()

    # Bands: a snapshot now (equipment, not people).
    counts = dict.fromkeys(band_services.DISPLAY_STATUSES, 0)
    open_loans = {loan.device_id: loan for loan in BandLoan.objects.filter(ngo_id=ngo_id, returned_at__isnull=True)}
    for device in Device.objects.filter(owner_ngo_id=ngo_id):
        counts[band_services.live_status(device, open_loans.get(device.pk), now=now)] += 1
    in_field = (
        counts[Device.NGO_DEPLOYED]
        + counts[band_services.LIVE_OFFLINE]
        + counts[band_services.LIVE_LOW_BATTERY]
        + counts[Device.NGO_RECALL_PENDING]
    )
    bands = {
        "total": sum(counts.values()),
        "available": counts[Device.NGO_IN_STOCK],
        "deployed": in_field,
        "offline": counts[band_services.LIVE_OFFLINE],
        "low_battery": counts[band_services.LIVE_LOW_BATTERY],
        "recall_pending": counts[Device.NGO_RECALL_PENDING],
        "returned": counts[Device.NGO_RETURNED],
        "faulty_or_retired": counts[Device.NGO_RETIRED],
        "offline_rate_percent": round(100 * counts[band_services.LIVE_OFFLINE] / in_field, 1) if in_field else None,
        "lent_in_period": BandLoan.objects.filter(ngo_id=ngo_id, loaned_at__gte=since, loaned_at__lt=until).count(),
    }

    applications = BandApplication.objects.filter(ngo_id=ngo_id, created_at__gte=since, created_at__lt=until)
    by_status = dict(applications.values_list("status").annotate(n=Count("pk")).order_by())
    # Review batch 60: each split adds up to the exact total beside it, so a lone
    # "<5" part was the total minus the others (as batches 36/42 found for surveys
    # and the impact report): every split goes through ``protected_counts``.
    from momcare_platform.modules.pregnancy.outreach.surveys import protected_counts  # noqa: PLC0415

    application_rows = {
        "received": people(applications.count()),
        **protected_counts(
            {
                "approved": by_status.get(BandApplication.STATUS_APPROVED, 0),
                "rejected": by_status.get(BandApplication.STATUS_REJECTED, 0),
                "pending": by_status.get(BandApplication.STATUS_PENDING, 0),
            }
        ),
        **protected_counts(
            {
                "from_mothers_app": applications.filter(source=BandApplication.SOURCE_MOTHER_APP).count(),
                "from_hospitals": applications.filter(source=BandApplication.SOURCE_HOSPITAL).count(),
            }
        ),
    }

    camps = HealthCamp.objects.filter(ngo_id=ngo_id, starts_at__gte=since, starts_at__lt=until)
    held = camps.filter(status=HealthCamp.STATUS_COMPLETED)
    attendance = held.aggregate(expected=Sum("expected_attendance"), actual=Sum("actual_attendance"))
    camp_rows = {
        "scheduled": camps.filter(status=HealthCamp.STATUS_SCHEDULED).count(),
        "held": held.count(),
        "cancelled": camps.filter(status=HealthCamp.STATUS_CANCELLED).count(),
        "expected_attendance_at_held_camps": people(attendance["expected"] or 0),
        "actual_attendance": people(attendance["actual"] or 0),
        # Phase 22 (design N5): what the camps' screening found, and where the
        # referrals sent on it ended (counts of people, the same "<5" rule).
        "screening": _camp_screening(ngo_id, camps),
    }

    offered = EmergencyOffer.objects.filter(ngo_id=ngo_id, offered_at__gte=since, offered_at__lt=until)
    owned = EmergencyCase.objects.filter(owner_ngo_id=ngo_id, requested_at__gte=since, requested_at__lt=until)
    owned_rows = list(owned)
    emergencies = {
        "requests_received": people(offered.count()),
        "declined": people(offered.filter(declined_at__isnull=False).count()),
        "accepted": people(len(owned_rows)),
        "handed_to_hospital": people(sum(1 for c in owned_rows if c.handed_over_at is not None)),
        **protected_counts(
            {
                "closed": sum(1 for c in owned_rows if c.status == EmergencyCase.STATUS_CLOSED),
                "cancelled": sum(1 for c in owned_rows if c.status == EmergencyCase.STATUS_CANCELLED),
                "still_open": sum(1 for c in owned_rows if c.is_open),
            }
        ),
        "from_sos": people(sum(1 for c in owned_rows if c.source == EmergencyCase.SOURCE_SOS)),
        "from_hospitals": people(sum(1 for c in owned_rows if c.source == EmergencyCase.SOURCE_CLINICIAN)),
        "response_times": {
            "request_to_accept": _minutes(
                [c.seconds_to_accept for c in owned_rows if c.seconds_to_accept is not None]
            ),
            "request_to_arrival": _minutes(
                [c.seconds_to_arrive for c in owned_rows if c.seconds_to_arrive is not None]
            ),
            "request_to_handover": _minutes(
                [c.seconds_to_handover for c in owned_rows if c.seconds_to_handover is not None]
            ),
        },
        "by_district": _by_district(owned_rows),
    }

    programmes = Programme.objects.filter(ngo_id=ngo_id)
    beneficiaries = Beneficiary.objects.filter(ngo_id=ngo_id)
    programme_rows = {
        "active": programmes.filter(status=Programme.STATUS_ACTIVE).count(),
        "beneficiaries_active": people(beneficiaries.filter(exited_at__isnull=True).count()),
        "beneficiaries_enrolled_in_period": people(
            beneficiaries.filter(enrolled_at__gte=since, enrolled_at__lt=until).count()
        ),
        "beneficiaries_exited_in_period": people(
            beneficiaries.filter(exited_at__gte=since, exited_at__lt=until).count()
        ),
    }
    return {
        "period": {"from": start_day, "to": end_day},
        "generated_at": now,
        "suppression": f"Counts of 1 to {SUPPRESS_BELOW - 1} people are shown as '{SUPPRESSED}'; response times "
        f"need {SUPPRESS_BELOW} or more cases.",
        "bands": bands,
        "applications": application_rows,
        "camps": camp_rows,
        "emergencies": emergencies,
        "programmes": programme_rows,
    }


def _camp_screening(ngo_id, camps) -> dict:
    from momcare_platform.modules.pregnancy.community import camps as camp_screening  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.community.models import (  # noqa: PLC0415
        CommunityReferral,
        ScreeningResult,
    )

    return camp_screening.summary(
        ScreeningResult.objects.filter(ngo_id=ngo_id, camp__in=camps),
        CommunityReferral.objects.filter(ngo_id=ngo_id, screening__camp__in=camps),
    )


def _by_district(cases) -> list[dict]:
    tally: dict[str, int] = {}
    for case in cases:
        label = ", ".join(a.name for a in (case.admin2, case.admin1) if a is not None) or "Area not recorded"
        tally[label] = tally.get(label, 0) + 1
    # The districts add up to the exact "accepted": protected together (batch 60).
    from momcare_platform.modules.pregnancy.outreach.surveys import protected_counts  # noqa: PLC0415

    shown = protected_counts(tally)
    return [{"area": label, "cases": shown[label]} for label in sorted(tally)]


def report_rows(report: dict) -> list[tuple[str, str, str]]:
    """(section, metric, value) rows for the CSV export, flattened."""
    rows: list[tuple[str, str, str]] = [
        ("period", "from", str(report["period"]["from"])),
        ("period", "to", str(report["period"]["to"])),
    ]

    def walk(section: str, prefix: str, value) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(section, f"{prefix}{key}.", inner)
        elif isinstance(value, list):
            for item in value:
                rows.append((section, f"{prefix}{item['area']}", str(item["cases"])))
        else:
            rows.append((section, prefix.rstrip("."), "" if value is None else str(value)))

    for section in ("bands", "applications", "camps", "emergencies", "programmes"):
        walk(section, "", report[section])
    return rows


def active_counts(ngo_id) -> dict:
    """The dashboard's figures (the frontend's NgoDashboardSummary)."""
    return {
        "active_programmes": Programme.objects.filter(ngo_id=ngo_id, status=Programme.STATUS_ACTIVE).count(),
        "registered_beneficiaries": Beneficiary.objects.filter(ngo_id=ngo_id, exited_at__isnull=True).count(),
        "upcoming_camps": HealthCamp.objects.filter(
            ngo_id=ngo_id, status=HealthCamp.STATUS_SCHEDULED, ends_at__gte=timezone.now()
        ).count(),
    }


def camp_filter_upcoming(queryset, now=None):
    now = now or timezone.now()
    return queryset.filter(Q(status=HealthCamp.STATUS_SCHEDULED) & Q(ends_at__gte=now))
