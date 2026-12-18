"""Community referral with a closed loop to a hospital (Phase 21, design N2).

**What crosses the boundary, and how.** A referral row is visible to exactly
two tenants (RLS ``ngo OR to_organization``). The NGO writes a **frozen
summary** into it when it sends -- her name, phone, age, area, the month she
expects the birth, the danger signs its worker saw and its own screening values
(each labelled "measured by <NGO> on <date>") -- and the hospital reads only
that, never the NGO's register. Back the other way travel only the **status**
and an outcome **category** from a fixed list (no free text): received,
contacted, enrolled at <hospital> on <date>, not enrolled, did not attend,
closed. The patient a referral became is recorded on the hospital-only
``CommunityReferralLink``; the NGO never sees a patient id, MRN, pregnancy or
anything clinical.

**Never a reading.** The NGO's values stay in the summary; the hospital
measures again (design §7: NGO values are unverified to the hospital, and NGO
→ risk engine would be a second reading path). Enrolling her through the
onboarding form creates no reading from them.

**Not an alert.** A referral has no pregnancy yet: it is a notification to the
hospital's administrators and the target branch's care managers, and a
dashboard count.

**Consent.** Each referral needs her acknowledgement, for this referral, that
the summary goes to the named hospital (time, text version, method, who
recorded it) -- design X5's per-case acknowledgement; without it nothing is
sent. Her standing ``community_outreach`` consent must also still be granted.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import user_location_ids
from momcare_platform.modules.pregnancy.community.models import (
    METHOD_APP,
    METHOD_CHOICES,
    PURPOSE_COMMUNITY_OUTREACH,
    URGENCY_CHOICES,
    URGENCY_RANK,
    CommunityMember,
    CommunityReferral,
    CommunityReferralEvent,
    CommunityReferralLink,
    HomeVisit,
    ScreeningResult,
)
from momcare_platform.modules.pregnancy.community.services import (
    SCREENING_FIELDS,
    CommunityError,
    _actor_name,
    _num,
    check_text_version,
    has_consent,
    outreach_consent_held,
)
from momcare_platform.modules.pregnancy.symptoms import catalogue

FEATURE = "community_referrals"
CONSENT_PURPOSE = "community_referral"

# The categories a hospital may answer with, per outcome. A fixed list on
# purpose: no free text travels back to the NGO (it could carry clinical
# detail). Builder's call.
OUTCOME_REASONS: dict[str, tuple[str, ...]] = {
    CommunityReferral.STATUS_CONTACTED: (),
    CommunityReferral.STATUS_NOT_ENROLLED: (
        "declined_by_her",
        "not_pregnant",
        "already_registered",
        "outside_catchment",
        "other",
    ),
    CommunityReferral.STATUS_DID_NOT_ATTEND: ("could_not_reach", "did_not_come"),
    CommunityReferral.STATUS_CLOSED: ("duplicate", "referred_elsewhere", "moved_away", "other"),
}
REASON_LABELS = {
    "declined_by_her": "She chose not to register",
    "not_pregnant": "Not pregnant",
    "already_registered": "Already registered with a hospital",
    "outside_catchment": "Outside the hospital's area",
    "could_not_reach": "The hospital could not reach her",
    "did_not_come": "She did not come",
    "duplicate": "A duplicate referral",
    "referred_elsewhere": "Referred to another facility",
    "moved_away": "She moved away",
    "other": "Other",
    "consent_withdrawn": "She withdrew her consent",
    "cancelled_by_ngo": "Cancelled by the NGO",
}
CANCEL_REASONS = ("sent_in_error", "she_changed_her_mind", "went_elsewhere", "other")
REASON_LABELS.update(
    {
        "sent_in_error": "Sent in error",
        "she_changed_her_mind": "She changed her mind",
        "went_elsewhere": "She went to another facility",
    }
)
# Hospital transitions: what may follow what.
_HOSPITAL_FROM = {
    CommunityReferral.STATUS_CONTACTED: (CommunityReferral.STATUS_SENT, CommunityReferral.STATUS_RECEIVED),
    CommunityReferral.STATUS_NOT_ENROLLED: CommunityReferral.OPEN_STATUSES,
    CommunityReferral.STATUS_DID_NOT_ATTEND: CommunityReferral.OPEN_STATUSES,
    CommunityReferral.STATUS_CLOSED: CommunityReferral.OPEN_STATUSES,
}


# ── Which hospitals accept referrals ────────────────────────────────────────


def _feature_off_rows():
    from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415

    return ModuleRegistry.objects.filter(organization_id=OuterRef("pk"), module_key=FEATURE, is_active=False)


def accepting_hospitals(search: str = "", limit: int = 50) -> list[dict]:
    """Approved, active hospitals with ``community_referrals`` on: id, name,
    city and active branches (id, name) -- nothing else leaves the bypass."""
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    with bypass_rls():
        queryset = Organization.objects.filter(status=Organization.STATUS_APPROVED, is_active=True).exclude(
            Exists(_feature_off_rows())
        )
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(city__icontains=search))
        rows = list(queryset.order_by("name").values("pk", "name", "city")[:limit])
        branches: dict = {}
        for location_id, org_id, name in (
            Location.objects.filter(organization_id__in=[r["pk"] for r in rows], is_active=True)
            .order_by("name")
            .values_list("pk", "organization_id", "name")
        ):
            branches.setdefault(org_id, []).append({"id": str(location_id), "name": name})
    return [
        {"id": str(r["pk"]), "name": r["name"], "city": r["city"], "locations": branches.get(r["pk"], [])}
        for r in rows
    ]


def resolve_hospital(organization_id, location_id=None):
    """``(organization, location)`` for a referral, read under the bypass: an
    NGO session cannot see hospital rows. A hospital that does not exist, is
    not approved or active, is a 404; one that has switched referrals off is
    409 ``hospital_not_accepting`` (the picker would not have offered it)."""
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415
    from momcare_platform.core.organization import features  # noqa: PLC0415
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    with bypass_rls():
        organization = Organization.objects.filter(
            pk=organization_id, status=Organization.STATUS_APPROVED, is_active=True
        ).first()
        if organization is None:
            raise CommunityError("Hospital not found.", "hospital_not_found", 404, field="to_organization")
        if not features.is_enabled(FEATURE, organization.pk):
            raise CommunityError(
                "This hospital is not receiving community referrals.", "hospital_not_accepting", 409, "to_organization"
            )
        location = None
        if location_id:
            location = Location.objects.filter(pk=location_id, organization=organization, is_active=True).first()
            if location is None:
                raise CommunityError("Branch not found at this hospital.", "location_not_found", 404, "to_location")
    return organization, location


# ── The summary ─────────────────────────────────────────────────────────────


def build_summary(member: CommunityMember, *, ngo, signs: list[str], screening: ScreeningResult | None) -> dict:
    """What the hospital will read: the NGO's own record of her, frozen now.
    Screening values are the NGO's, labelled as such -- the hospital measures
    again."""
    summary: dict = {
        "name": member.name,
        "phone": member.phone,
        "age_years": member.age_years,
        "date_of_birth": member.date_of_birth.isoformat() if member.date_of_birth else None,
        "area": {
            "country_code": member.country_code,
            "admin1": member.admin1.name if member.admin1 else None,
            "admin2": member.admin2.name if member.admin2 else None,
            "village": member.village,
        },
        "expected_delivery_month": member.expected_delivery_month.strftime("%Y-%m")
        if member.expected_delivery_month
        else None,
        "danger_signs": [
            {
                "code": code,
                "label": catalogue.SIGNS_BY_CODE[code].label_en,
                "severity": catalogue.SIGNS_BY_CODE[code].severity,
            }
            for code in signs
            if code in catalogue.SIGNS_BY_CODE
        ],
        "ngo": {"name": ngo.name, "phone": ngo.phone, "badge": ngo.badge},
        "screening": None,
    }
    if screening is not None:
        when = timezone.localtime(screening.measured_at)
        summary["screening"] = {
            "label": (f"Measured by {ngo.name} on {when:%d %b %Y}. Not a hospital reading: please measure again."),
            "measured_by": ngo.name,
            "measured_at": screening.measured_at.isoformat(),
            "values": {name: _num(getattr(screening, name)) for name in SCREENING_FIELDS},
            "glucose_context": screening.glucose_context or None,
            "level": screening.level or None,
            "rules_crossed": [
                {"label": r["label"], "value": r["value"], "unit": r["unit"], "rule": r["rule"], "source": r["source"]}
                for r in screening.reasons
            ],
        }
    return summary


def reasons_for(signs: list[str], screening: ScreeningResult | None, extra: list[str]) -> list[dict]:
    rows = [
        {"kind": "danger_sign", "code": code, "label": catalogue.SIGNS_BY_CODE[code].label_en}
        for code in signs
        if code in catalogue.SIGNS_BY_CODE
    ]
    if screening is not None:
        rows += [{"kind": "screening", "code": r["metric"], "label": r["label"]} for r in screening.reasons]
    for code in extra:
        rows.append({"kind": code, "code": code, "label": "Routine booking" if code == "routine_booking" else code})
    return rows


# ── Sending ─────────────────────────────────────────────────────────────────


def check_acknowledgement(ack) -> dict:
    """Her acknowledgement for this referral: ``{acknowledged: true,
    method, text_version, acknowledged_at?}``. Without it nothing is sent."""
    if not isinstance(ack, dict) or ack.get("acknowledged") is not True:
        raise CommunityError(
            "She must agree that this summary goes to the named hospital (consent.acknowledged: true).",
            "consent_required",
            field="consent",
        )
    method = ack.get("method")
    if method not in dict(METHOD_CHOICES) or method == METHOD_APP:
        raise CommunityError("Say how she agreed: verbal, signed or thumbprint.", "invalid_method", field="consent")
    check_text_version(CONSENT_PURPOSE, ack.get("text_version") or "")
    return ack


@transaction.atomic
def send(
    *,
    ngo,
    member: CommunityMember,
    to_organization_id,
    to_location_id=None,
    urgency: str = "routine",
    signs: list[str] | None = None,
    screening: ScreeningResult | None = None,
    extra_reasons: list[str] | None = None,
    note: str = "",
    consent: dict,
    by,
    client_id=None,
    home_visit: HomeVisit | None = None,
) -> tuple[CommunityReferral, bool]:
    """Send one referral. ``(referral, created)``: a replayed client id returns
    the stored one. The urgency is never lower than the worst danger sign
    (an emergency sign makes an emergency referral)."""
    if client_id is not None:
        stored = CommunityReferral.objects.filter(ngo=ngo, sent_by=by, client_id=client_id).first()
        if stored is not None:
            return stored, False
    ack = check_acknowledgement(consent)
    if not outreach_consent_held(member):
        raise CommunityError(
            "Her consent to the NGO keeping her details is not granted; no referral can be sent.",
            "consent_withdrawn",
            409,
        )
    if urgency not in dict(URGENCY_CHOICES):
        raise CommunityError("Choose emergency, urgent or routine.", "invalid_urgency", field="urgency")
    signs = list(signs or [])
    worst = catalogue.worst_severity(signs)
    floor = {"emergency": "emergency", "urgent": "urgent"}.get(worst, "routine")
    if URGENCY_RANK[floor] > URGENCY_RANK[urgency]:
        urgency = floor
    if not signs and screening is None and not extra_reasons:
        extra_reasons = ["routine_booking"]
    organization, location = resolve_hospital(to_organization_id, to_location_id)
    now = timezone.now()
    acknowledged_at = ack.get("acknowledged_at") or now
    try:
        with transaction.atomic():
            referral = CommunityReferral.objects.create(
                ngo=ngo,
                member=member,
                home_visit=home_visit,
                client_id=client_id,
                screening=screening,
                to_organization_id=organization.pk,
                to_location_id=location.pk if location else None,
                ngo_name=ngo.name,
                hospital_name=organization.name,
                location_name=location.name if location else "",
                urgency=urgency,
                reasons=reasons_for(signs, screening, extra_reasons or []),
                note=(note or "").strip()[:1000],
                summary=build_summary(member, ngo=ngo, signs=signs, screening=screening),
                consent_acknowledged_at=acknowledged_at,
                consent_text_version=ack["text_version"],
                consent_method=ack["method"],
                sent_by=by,
                sent_by_name=_actor_name(by),
                sent_at=now,
            )
    except IntegrityError as exc:
        # A retried batch racing the first copy (review batch 45): the first
        # one stored THIS referral; answer it as the replay it is.
        if client_id is not None:
            stored = CommunityReferral.objects.filter(ngo=ngo, sent_by=by, client_id=client_id).first()
            if stored is not None:
                return stored, False
        if "community_referral_one_open_per_hospital" in str(exc):
            raise CommunityError(
                "She already has an open referral to this hospital.", "duplicate_referral", 409
            ) from None
        raise
    CommunityReferralEvent.objects.create(
        referral=referral, side=CommunityReferralEvent.SIDE_NGO, event_type="sent", actor_name=_actor_name(by)
    )
    _notify_hospital(referral)
    return referral, True


@transaction.atomic
def cancel(referral: CommunityReferral, *, by, reason: str) -> CommunityReferral:
    if reason not in CANCEL_REASONS:
        raise CommunityError(f"Choose a reason: {', '.join(CANCEL_REASONS)}.", "invalid_reason", field="reason")
    locked = CommunityReferral.objects.select_for_update().get(pk=referral.pk)
    if locked.status not in (CommunityReferral.STATUS_SENT, CommunityReferral.STATUS_RECEIVED):
        raise CommunityError("Only a referral the hospital has not acted on can be cancelled.", "not_cancellable", 409)
    locked.status, locked.cancelled_at, locked.outcome_reason = (
        CommunityReferral.STATUS_CANCELLED,
        timezone.now(),
        reason,
    )
    locked.save(update_fields=["status", "cancelled_at", "outcome_reason", "updated_at"])
    CommunityReferralEvent.objects.create(
        referral=locked,
        side=CommunityReferralEvent.SIDE_NGO,
        event_type=CommunityReferral.STATUS_CANCELLED,
        reason_category=reason,
        actor_name=_actor_name(by),
    )
    return locked


# ── The hospital's side ─────────────────────────────────────────────────────


@transaction.atomic
def acknowledge(referral: CommunityReferral, *, by) -> CommunityReferral:
    locked = CommunityReferral.objects.select_for_update().get(pk=referral.pk)
    if locked.status != CommunityReferral.STATUS_SENT:
        raise CommunityError(
            f"This referral is already {locked.get_status_display().lower()}.", "already_received", 409
        )
    locked.status, locked.received_at = CommunityReferral.STATUS_RECEIVED, timezone.now()
    locked.save(update_fields=["status", "received_at", "updated_at"])
    _hospital_event(locked, CommunityReferral.STATUS_RECEIVED, by=by)
    return locked


@transaction.atomic
def record_outcome(referral: CommunityReferral, *, by, outcome: str, reason: str = "") -> CommunityReferral:
    if outcome not in OUTCOME_REASONS:
        raise CommunityError(
            "Choose contacted, not_enrolled, did_not_attend or closed (enrolment happens through the onboarding "
            "form).",
            "invalid_outcome",
            field="outcome",
        )
    allowed = OUTCOME_REASONS[outcome]
    if allowed and reason not in allowed:
        raise CommunityError(f"Choose a reason: {', '.join(allowed)}.", "invalid_reason", field="reason")
    if not allowed and reason:
        raise CommunityError("No reason is recorded for this step.", "invalid_reason", field="reason")
    locked = CommunityReferral.objects.select_for_update().get(pk=referral.pk)
    if locked.status not in _HOSPITAL_FROM[outcome]:
        raise CommunityError(f"This referral is already {locked.get_status_display().lower()}.", "not_open", 409)
    now = timezone.now()
    locked.status = outcome
    if outcome == CommunityReferral.STATUS_CONTACTED:
        locked.contacted_at = now
        locked.received_at = locked.received_at or now
    else:
        locked.outcome_at, locked.outcome_reason = now, reason
        locked.received_at = locked.received_at or now
    locked.save()
    _hospital_event(locked, outcome, by=by, reason=reason)
    if outcome == CommunityReferral.STATUS_DID_NOT_ATTEND:
        _open_follow_up_task(locked)
    return locked


@transaction.atomic
def mark_enrolled(referral: CommunityReferral, *, patient, by) -> CommunityReferral:
    """Saving the onboarding form with ``community_referral``: the enrolment.
    Called by ``POST /api/patients/`` (through importlib, core never imports
    modules) in the onboarding's own transaction, so a refused onboarding
    leaves the referral open. Writes the hospital-only link."""
    locked = CommunityReferral.objects.select_for_update().get(pk=referral.pk)
    if locked.status not in CommunityReferral.OPEN_STATUSES:
        raise CommunityError(f"This referral is already {locked.get_status_display().lower()}.", "not_open", 409)
    now = timezone.now()
    locked.status, locked.outcome_at, locked.outcome_reason = CommunityReferral.STATUS_ENROLLED, now, ""
    locked.received_at = locked.received_at or now
    locked.save()
    CommunityReferralLink.objects.create(
        organization_id=locked.to_organization_id, referral=locked, patient=patient, created_by=by
    )
    _hospital_event(locked, CommunityReferral.STATUS_ENROLLED, by=by)
    return locked


def within_reach(queryset, user):
    """The hospital side's branch reach: an admin every referral of the
    hospital, anyone else their branches' plus the unbranched ones."""
    if user is None or user.is_superuser or user.role_code == settings.ROLE_HOSPITAL_ADMIN:
        return queryset
    return queryset.filter(Q(to_location__isnull=True) | Q(to_location_id__in=user_location_ids(user)))


def referral_for_onboarding(organization_id, raw_id, user=None) -> CommunityReferral:
    """The open referral an onboarding form answers, found inside this
    hospital and the caller's branch reach only (another hospital's, or a
    branch the caller cannot read, is "not found" -- review batch 53: staff of
    another branch could enrol from a referral their inbox answered 404 to)."""
    import uuid  # noqa: PLC0415

    try:
        pk = uuid.UUID(str(raw_id))
    except ValueError, TypeError, AttributeError:
        raise CommunityError("Referral not found.", "not_found", 404, field="community_referral") from None
    referral = within_reach(CommunityReferral.objects.filter(pk=pk, to_organization_id=organization_id), user).first()
    if referral is None:
        raise CommunityError("Referral not found.", "not_found", 404, field="community_referral")
    if not referral.is_open:
        raise CommunityError(f"This referral was already {referral.get_status_display().lower()}.", "not_open", 409)
    return referral


def _hospital_event(referral: CommunityReferral, event_type: str, *, by, reason: str = "") -> None:
    CommunityReferralEvent.objects.create(
        referral=referral,
        side=CommunityReferralEvent.SIDE_HOSPITAL,
        event_type=event_type,
        reason_category=reason,
        actor_name=_actor_name(by),
    )
    _notify_ngo(referral)


def _open_follow_up_task(referral: CommunityReferral) -> None:
    """The hospital says she did not attend: a coordinator follows her up
    (the CHT pattern; one open task per woman)."""
    from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415

    with bypass_rls():  # the hospital's session cannot write the NGO's tasks
        if NgoTask.objects.filter(
            community_member_id=referral.member_id,
            task_type=NgoTask.TYPE_REFERRAL_FOLLOW_UP,
            status__in=NgoTask.OPEN_STATUSES,
        ).exists():
            return
        member = CommunityMember.objects.get(pk=referral.member_id)
        if member.is_deidentified or not has_consent(member, PURPOSE_COMMUNITY_OUTREACH):
            # She withdrew: outreach to her has ended (her open tasks were
            # cancelled), so the hospital's "did not attend" opens none.
            return
        NgoTask.objects.create(
            ngo_id=referral.ngo_id,
            task_type=NgoTask.TYPE_REFERRAL_FOLLOW_UP,
            community_member_id=referral.member_id,
            referral=referral,
            title=f"Follow up {member.name or 'a member'}: did not attend {referral.hospital_name}",
            detail=f"Referral sent on {timezone.localtime(referral.sent_at):%d %b %Y}.",
            due_at=timezone.now() + timedelta(days=2),
            assigned_to_id=member.assigned_worker_id,
        )


# ── Notifications ───────────────────────────────────────────────────────────


def _notify_hospital(referral: CommunityReferral) -> None:
    """The hospital's administrators and the target branch's care managers
    (every care manager when no branch was named). Recipients are read under
    the bypass (the sending NGO's session cannot see hospital accounts); only
    the notification rows leave it. The text names the NGO and the urgency,
    never her."""
    from momcare_platform.core.notifications.channels import notify  # noqa: PLC0415
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        people = User.objects.filter(organization_id=referral.to_organization_id, is_active=True)
        managers = people.filter(role__code=settings.ROLE_CARE_MANAGER)
        if referral.to_location_id:
            managers = managers.filter(locations=referral.to_location_id)
        recipients = list(people.filter(role__code=settings.ROLE_HOSPITAL_ADMIN)) + list(managers)
    notify(
        recipients,
        notification_type=Notification.TYPE_COMMUNITY_REFERRAL_RECEIVED,
        text=f"New {referral.get_urgency_display().lower()} community referral from {referral.ngo_name}.",
        target_kind=Notification.TARGET_COMMUNITY_REFERRAL,
        target_id=referral.pk,
    )


def _notify_ngo(referral: CommunityReferral) -> None:
    """The NGO's portal people (admins and coordinators): the status in words,
    never a reason beyond its category."""
    from momcare_platform.core.common.permissions import NGO_ROLE_CODES  # noqa: PLC0415
    from momcare_platform.core.notifications.channels import notify  # noqa: PLC0415
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        recipients = list(User.objects.filter(ngo_id=referral.ngo_id, is_active=True, role__code__in=NGO_ROLE_CODES))
    notify(
        recipients,
        notification_type=Notification.TYPE_COMMUNITY_REFERRAL_UPDATED,
        text=f"{referral.hospital_name}: referral {referral.get_status_display().lower()}.",
        target_kind=Notification.TARGET_COMMUNITY_REFERRAL,
        target_id=referral.pk,
    )


# ── Payloads (built field by field) ─────────────────────────────────────────


def _event_rows(referral: CommunityReferral, *, viewer_side: str, events=None) -> list[dict]:
    rows = []
    for event in events if events is not None else referral.events.all():
        rows.append(
            {
                "type": event.event_type,
                "label": dict(CommunityReferral.STATUS_CHOICES).get(event.event_type, event.event_type),
                "side": event.side,
                "reason": event.reason_category or None,
                "reason_label": REASON_LABELS.get(event.reason_category) if event.reason_category else None,
                # A name never crosses the boundary.
                "by": event.actor_name if event.side == viewer_side else None,
                "at": event.created_at,
            }
        )
    return rows


def outcome_text(referral: CommunityReferral) -> str:
    when = referral.outcome_at or referral.cancelled_at or referral.contacted_at or referral.received_at
    day = f" on {timezone.localtime(when):%d %b %Y}" if when else ""
    if referral.status == CommunityReferral.STATUS_ENROLLED:
        return f"Enrolled at {referral.hospital_name}{day}."
    if referral.status == CommunityReferral.STATUS_SENT:
        return f"Sent to {referral.hospital_name}; not opened yet."
    label = referral.get_status_display()
    reason = REASON_LABELS.get(referral.outcome_reason)
    return f"{label}{day}" + (f": {reason.lower()}." if reason else ".")


def ngo_payload(referral: CommunityReferral, *, member: CommunityMember | None = None, detail: bool = False) -> dict:
    """What the NGO reads: its own summary (identity hidden once she withdrew
    consent), the hospital's name, the status and outcome category. Never a
    patient, pregnancy, MRN or anything clinical from the hospital: the link
    table is not even readable in its session."""
    member = member if member is not None else referral.member
    body = {
        "id": str(referral.pk),
        "member": {"id": str(member.pk), "name": member.name or None, "deidentified": member.is_deidentified},
        "hospital": {"id": str(referral.to_organization_id), "name": referral.hospital_name},
        "location": (
            {"id": str(referral.to_location_id), "name": referral.location_name} if referral.to_location_id else None
        ),
        "urgency": referral.urgency,
        "reasons": referral.reasons,
        "status": referral.status,
        "status_label": referral.get_status_display(),
        "outcome": outcome_text(referral),
        "outcome_reason": referral.outcome_reason or None,
        "outcome_reason_label": REASON_LABELS.get(referral.outcome_reason) if referral.outcome_reason else None,
        "sent_by": referral.sent_by_name,
        "sent_at": referral.sent_at,
        "received_at": referral.received_at,
        "outcome_at": referral.outcome_at,
        "cancelled_at": referral.cancelled_at,
        "home_visit_id": str(referral.home_visit_id) if referral.home_visit_id else None,
    }
    if detail:
        summary = referral.summary
        if member.is_deidentified:
            from momcare_platform.modules.pregnancy.community.services import strip_identity  # noqa: PLC0415

            summary = strip_identity(summary)
        body.update(
            {
                "summary": summary,
                # The worker's free text about her goes with her identity
                # (review batch 32: a received referral kept it after she
                # withdrew); the hospital's copy keeps it.
                "note": "" if member.is_deidentified else referral.note,
                "consent": {
                    "acknowledged_at": referral.consent_acknowledged_at,
                    "text_version": referral.consent_text_version,
                    "method": referral.consent_method,
                },
                "events": _event_rows(referral, viewer_side=CommunityReferralEvent.SIDE_NGO),
            }
        )
    return body


def hospital_payload(referral: CommunityReferral, *, detail: bool = False, patient_id=None) -> dict:
    """What the receiving hospital reads: the frozen summary the NGO sent (its
    screening labelled as the NGO's), never the NGO's register."""
    summary = referral.summary or {}
    body = {
        "id": str(referral.pk),
        "ngo": {"name": referral.ngo_name, "phone": (summary.get("ngo") or {}).get("phone")},
        "location": (
            {"id": str(referral.to_location_id), "name": referral.location_name} if referral.to_location_id else None
        ),
        "urgency": referral.urgency,
        "reasons": referral.reasons,
        "status": referral.status,
        "status_label": referral.get_status_display(),
        "outcome_reason": referral.outcome_reason or None,
        "name": summary.get("name"),
        "area": summary.get("area"),
        "expected_delivery_month": summary.get("expected_delivery_month"),
        "has_ngo_screening": bool(summary.get("screening")),
        "sent_at": referral.sent_at,
        "received_at": referral.received_at,
        "contacted_at": referral.contacted_at,
        "outcome_at": referral.outcome_at,
        "cancelled_at": referral.cancelled_at,
        "patient_id": str(patient_id) if patient_id else None,
    }
    if detail:
        name = (summary.get("name") or "").strip()
        first, _, last = name.partition(" ")
        body.update(
            {
                "summary": summary,
                "note": referral.note,
                "sent_by": referral.sent_by_name,
                "consent": {
                    "acknowledged_at": referral.consent_acknowledged_at,
                    "text_version": referral.consent_text_version,
                    "method": referral.consent_method,
                },
                # The onboarding form's pre-fill: identity only. The NGO's
                # screening values are never offered as a reading.
                "prefill": {
                    "first_name": first or None,
                    "last_name": last or None,
                    "phone": summary.get("phone"),
                    "date_of_birth": summary.get("date_of_birth"),
                    "community_referral": str(referral.pk),
                },
                "outcome_choices": {k: list(v) for k, v in OUTCOME_REASONS.items()},
                "events": _event_rows(referral, viewer_side=CommunityReferralEvent.SIDE_HOSPITAL),
            }
        )
    return body


def pending_count(organization_id, user=None) -> int:
    """Open referrals the caller can open (review batch 65: the badge counted
    other branches' referrals, which the inbox answers 404)."""
    return within_reach(
        CommunityReferral.objects.filter(
            to_organization_id=organization_id, status__in=CommunityReferral.OPEN_STATUSES
        ),
        user,
    ).count()
