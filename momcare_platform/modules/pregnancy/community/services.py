"""NGO field work: members, their NGO-side consent, checklists, screenings and
home visits (Phase 21, design N1 / X5 / X7).

Every function here runs inside an NGO session (``app.current_ngo_id``) or,
for her own app, under the bypass filtered on her account. Nothing here reads
or writes a hospital table: the only data that ever leaves the NGO is a
community referral's frozen summary (``referrals.py``).

Clinical content is never typed here: danger signs are the codes of the
existing catalogue (``symptoms/catalogue.py``, WHO PCPNC), screening levels come
from ``momcare_model.safety_net.evaluate()`` with the platform rules only, and
plausibility from ``VITAL_LIMITS``. Not reviewed by an obstetrician.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import F, Value
from django.db.models.functions import Replace
from django.utils import timezone

from momcare_model import safety_net
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.community.models import (
    CHECKLIST_PHASE_CHOICES,
    GRANTED,
    ITEM_CHOICE,
    ITEM_NUMBER,
    ITEM_TEXT,
    ITEM_TYPES,
    ITEM_YES_NO,
    PURPOSE_CHOICES,
    PURPOSE_COMMUNITY_OUTREACH,
    PURPOSE_HOME_LOCATION,
    WITHDRAWN,
    CommunityConsent,
    CommunityConsentEvent,
    CommunityMember,
    CommunityReferral,
    CommunityReferralEvent,
    HomeVisit,
    ScreeningResult,
    VisitChecklist,
)
from momcare_platform.modules.pregnancy.symptoms import catalogue

PURPOSES = tuple(code for code, _ in PURPOSE_CHOICES)
# A check-in further than this from her registered home is flagged (never
# refused): rural GPS is often poor and is easy to spoof, so a flag for a
# coordinator to look at is all it can honestly support. Builder's call.
FAR_FROM_HOME_METRES = 500
MAX_CHECKLIST_ITEMS = 40
MAX_CHOICES = 12
MAX_ANSWER_TEXT = 200
# Every follow-up task about a woman is titled "Follow up <name>: <what>"
# (here and in referrals.py); de-identification rewrites the name's place.
FOLLOW_UP_PREFIX = "Follow up "
# The vitals a home screening may carry (the field kit: BP cuff, thermometer,
# point-of-care Hb and glucose meters) and the safety-net input each feeds.
SCREENING_FIELDS = ("systolic_bp", "diastolic_bp", "heart_rate", "body_temp_f", "hemoglobin", "blood_glucose")


class CommunityError(Exception):
    """A refused request; the message is safe to show. ``status`` is the HTTP
    status the API answers with."""

    def __init__(self, message: str, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


# ── Consent (the NGO-side store, design X5) ─────────────────────────────────


def text_versions(purpose: str) -> list[str]:
    return list(settings.MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS.get(purpose) or [])


def current_text_version(purpose: str) -> str:
    versions = text_versions(purpose)
    return versions[-1] if versions else ""


def check_text_version(purpose: str, version: str) -> None:
    if version not in text_versions(purpose):
        raise CommunityError(
            f"Unknown wording version for '{purpose}'. Current: {current_text_version(purpose)}.",
            "unknown_text_version",
            field="text_version",
        )


def has_consent(member: CommunityMember, purpose: str) -> bool:
    """Never asked = no; withdrawn = no."""
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown community consent purpose: {purpose}")
    return CommunityConsent.objects.filter(member=member, purpose=purpose, status=GRANTED).exists()


def outreach_consent_held(member: CommunityMember) -> bool:
    """Her ``community_outreach`` consent, checked under a lock on her row.

    A withdrawal locks the same row before it de-identifies her, so a visit,
    screening, referral or distribution being written for her either finishes
    first (and is swept) or sees the withdrawal: unlocked, a row committed just
    after the sweep kept her notes, check-in or a referral naming her."""
    rows = CommunityMember.objects.select_for_update().filter(pk=member.pk).values_list("deidentified_at", flat=True)
    found = list(rows)  # one locking query: [] = no such row, [None] = not de-identified
    if found != [None]:
        return False
    return has_consent(member, PURPOSE_COMMUNITY_OUTREACH)


def consent_states(member: CommunityMember) -> dict[str, dict]:
    rows = {row.purpose: row for row in CommunityConsent.objects.filter(member=member)}
    states = {}
    for purpose in PURPOSES:
        row = rows.get(purpose)
        states[purpose] = {
            "status": row.status if row else "not_asked",
            "text_version": row.text_version if row else None,
            "method": row.method if row else None,
            "changed_at": row.changed_at if row else None,
        }
    return states


def record_consent(
    member: CommunityMember,
    *,
    purpose: str,
    status: str,
    text_version: str,
    method: str,
    by,
    via: str,
    recorded_at: datetime | None = None,
    client_id=None,
) -> tuple[CommunityConsentEvent, bool]:
    """The one writer. Returns ``(event, created)``; a replayed client id
    returns the stored event (``created=False``). Withdrawing
    ``community_outreach`` de-identifies her; withdrawing ``home_location``
    clears her home's coordinates."""
    if purpose not in PURPOSES:
        raise CommunityError("Unknown consent purpose.", "unknown_purpose", field="purpose")
    if status not in (GRANTED, WITHDRAWN):
        raise CommunityError("Choose granted or withdrawn.", "invalid_status", field="status")
    check_text_version(purpose, text_version)
    if client_id is not None:
        stored = CommunityConsentEvent.objects.filter(
            ngo_id=member.ngo_id, recorded_by=by, client_id=client_id
        ).first()
        if stored is not None:
            return stored, False
    # Her row is locked first: writers for her check consent under the same
    # lock (outreach_consent_held), so none commits behind the de-identification.
    member.deidentified_at = (
        CommunityMember.objects.select_for_update()
        .filter(pk=member.pk)
        .values_list("deidentified_at", flat=True)
        .get()
    )
    if member.is_deidentified and status == GRANTED:
        raise CommunityError(
            "Her details were removed when she withdrew consent. Register her again if she agrees.",
            "member_deidentified",
            status=409,
        )
    now = timezone.now()
    current = CommunityConsent.objects.select_for_update().filter(member=member, purpose=purpose).first()
    previous = current.status if current else ""
    # A grant recorded offline before her newer withdrawal (synced late) is
    # history only: an older "yes" never brings back consent she took away
    # since. A withdrawal always applies, however late it arrives.
    outdated_grant = (
        status == GRANTED
        and current is not None
        and current.status == WITHDRAWN
        and recorded_at is not None
        and recorded_at < current.changed_at
    )
    if outdated_grant:
        pass
    elif current is None:
        CommunityConsent.objects.create(
            ngo_id=member.ngo_id,
            member=member,
            purpose=purpose,
            status=status,
            text_version=text_version,
            method=method,
            recorded_by=by,
            recorded_via=via,
            changed_at=recorded_at or now,
        )
    else:
        current.status, current.text_version, current.method = status, text_version, method
        current.recorded_by, current.recorded_via, current.changed_at = by, via, recorded_at or now
        current.save()
    event = CommunityConsentEvent.objects.create(
        ngo_id=member.ngo_id,
        member=member,
        purpose=purpose,
        status=status,
        previous_status=previous,
        text_version=text_version,
        method=method,
        recorded_by=by,
        recorded_via=via,
        recorded_at=recorded_at or now,
        client_id=client_id,
    )
    if status == WITHDRAWN and previous != WITHDRAWN:
        if purpose == PURPOSE_COMMUNITY_OUTREACH:
            deidentify(member, by=by)
        elif purpose == PURPOSE_HOME_LOCATION and member.home_latitude is not None:
            member.home_latitude = member.home_longitude = None
            member.save(update_fields=["home_latitude", "home_longitude", "updated_at"])
    # Her consents ride on her row in the field app's changes feed, which picks
    # rows by updated_at: a grant, or a withdrawal that cleared nothing, never
    # reached the worker's phone (review batch 35).
    CommunityMember.objects.filter(pk=member.pk).update(updated_at=timezone.now())
    return event, True


def deidentify(member: CommunityMember, *, by) -> None:
    """Her consent to the NGO holding her details is gone: clear them.

    Kept, de-identified, for the programme's counts: her area (province and
    district), her approximate age and expected month, her visits' dates,
    danger-sign codes, outcomes and screening values. Cleared: her name, phone,
    village, date of birth, home location, her app link and link code, every
    visit's free text and check-in coordinates. A referral the hospital has
    not received yet is cancelled and its summary stripped of who she is; one
    the hospital already has stays with the hospital (it was sent with her
    per-referral acknowledgement; she deals with the hospital directly)."""
    from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415

    now = timezone.now()
    if member.name:
        # Task titles quoted her name ("Follow up Ayesha Khan: ..."), and the
        # field app's changes feed sent them back after her name was cleared.
        NgoTask.objects.filter(community_member=member).update(
            title=Replace(F("title"), Value(member.name), Value("a member")), updated_at=now
        )
    # A title written before her name was edited quotes the EARLIER name, which
    # the replace above cannot find (review batch 33): the follow-up titles are
    # "Follow up <name>: <what>", so whatever stands in the name's place goes.
    for task in NgoTask.objects.filter(community_member=member, title__startswith=FOLLOW_UP_PREFIX):
        _, sep, rest = task.title[len(FOLLOW_UP_PREFIX) :].partition(": ")
        if sep:
            NgoTask.objects.filter(pk=task.pk).update(title=f"{FOLLOW_UP_PREFIX}a member: {rest}", updated_at=now)
    member.name = ""
    member.phone = ""
    member.village = ""
    member.date_of_birth = None
    member.home_latitude = member.home_longitude = None
    member.user = None
    member.linked_at = None
    member.link_code_hash = ""
    member.link_code_expires_at = None
    member.status = CommunityMember.STATUS_WITHDRAWN
    member.deidentified_at = now
    member.save()
    for visit in HomeVisit.objects.filter(member=member, deidentified_at__isnull=True).select_related("checklist"):
        # Checklist text answers are free text too (the trigger allows this
        # one de-identifying update, community 0004).
        text_codes = {
            item.get("code")
            for item in ((visit.checklist.items if visit.checklist else None) or [])
            if item.get("type") == ITEM_TEXT
        }
        answers = {code: ("" if code in text_codes else value) for code, value in (visit.answers or {}).items()}
        HomeVisit.objects.filter(pk=visit.pk).update(
            notes="", answers=answers, checkin_latitude=None, checkin_longitude=None, deidentified_at=now
        )
    for referral in CommunityReferral.objects.select_for_update().filter(
        member=member, status=CommunityReferral.STATUS_SENT
    ):
        referral.status = CommunityReferral.STATUS_CANCELLED
        referral.cancelled_at = now
        referral.outcome_reason = "consent_withdrawn"
        referral.summary = strip_identity(referral.summary)
        referral.note = ""  # the worker's free text about her
        referral.save(update_fields=["status", "cancelled_at", "outcome_reason", "summary", "note", "updated_at"])
        CommunityReferralEvent.objects.create(
            referral=referral,
            side=CommunityReferralEvent.SIDE_NGO,
            event_type=CommunityReferral.STATUS_CANCELLED,
            reason_category="consent_withdrawn",
            actor_name=_actor_name(by),
        )
    # Her other referrals keep their stored summary (the hospital's record; the
    # NGO's payload strips identity on read), but the field app's changes feed
    # must send them again, or a phone keeps her name on them (review batch 53).
    CommunityReferral.objects.filter(member=member).update(updated_at=now)
    # A finished task's note is a coordinator's free text about her ("called
    # Ayesha on 0300..., moved to her mother's") -- review batch 42: it stayed,
    # in the portal and the field app's changes feed.
    NgoTask.objects.filter(community_member=member).exclude(status__in=NgoTask.OPEN_STATUSES).exclude(
        resolution_note=""
    ).update(resolution_note="", updated_at=now)
    NgoTask.objects.filter(community_member=member, status__in=NgoTask.OPEN_STATUSES).update(
        status=NgoTask.STATUS_CANCELLED, resolution_note="Consent withdrawn", updated_at=now
    )


IDENTITY_KEYS = ("name", "phone", "date_of_birth", "village")


def strip_identity(summary: dict) -> dict:
    cleaned = {k: v for k, v in (summary or {}).items() if k not in IDENTITY_KEYS}
    area = dict(cleaned.get("area") or {})
    area.pop("village", None)
    if area:
        cleaned["area"] = area
    cleaned["deidentified"] = True
    return cleaned


def _actor_name(user) -> str:
    if user is None:
        return ""
    return (getattr(user, "full_name", "") or user.email or "")[:130]


# ── Members ─────────────────────────────────────────────────────────────────


def is_field_worker(user) -> bool:
    return getattr(user, "role_code", None) == settings.ROLE_NGO_FIELD_WORKER


def members_for(user, queryset=None):
    """What this NGO person may work in the field: a field worker their own
    (assigned to them or registered by them); a coordinator or admin the whole
    NGO's. The caller has already scoped ``queryset`` to the NGO."""
    from django.db.models import Q  # noqa: PLC0415

    queryset = queryset if queryset is not None else CommunityMember.objects.filter(ngo_id=user.ngo_id)
    if is_field_worker(user):
        return queryset.filter(Q(assigned_worker=user) | Q(created_by=user))
    return queryset


def check_home_location(latitude, longitude) -> None:
    if (latitude is None) != (longitude is None):
        raise CommunityError("Send both coordinates of her home, or neither.", "home_pair", field="home_latitude")


@transaction.atomic
def create_member(ngo, *, data: dict, consent: dict, by, via: str, client_id=None) -> tuple[CommunityMember, bool]:
    """Register a woman, with her ``community_outreach`` consent in the same
    transaction: without it the NGO may not keep her name at all (never asked =
    no). Her home's coordinates are kept only if she also agreed to
    ``home_location``. A replayed client id returns the stored row."""
    if client_id is not None:
        stored = CommunityMember.objects.filter(ngo=ngo, created_by=by, client_id=client_id).first()
        if stored is not None:
            return stored, False
    if not consent or consent.get("status") != GRANTED:
        raise CommunityError(
            "Record her consent to the NGO keeping her details (community_outreach) before registering her.",
            "consent_required",
            field="consent",
        )
    home_lat, home_lng = data.pop("home_latitude", None), data.pop("home_longitude", None)
    check_home_location(home_lat, home_lng)
    wants_home = bool(consent.get("home_location"))
    if home_lat is not None and not wants_home:
        raise CommunityError(
            "Her home's location is kept only with her home_location consent.",
            "home_location_consent_required",
            field="home_latitude",
        )
    assigned = data.pop("assigned_worker", None) or (by if is_field_worker(by) else None)
    member = CommunityMember.objects.create(
        ngo=ngo,
        client_id=client_id,
        created_by=by,
        assigned_worker=assigned,
        home_latitude=home_lat if wants_home else None,
        home_longitude=home_lng if wants_home else None,
        **data,
    )
    method, version, at = consent["method"], consent["text_version"], consent.get("recorded_at")
    record_consent(
        member,
        purpose=PURPOSE_COMMUNITY_OUTREACH,
        status=GRANTED,
        text_version=version,
        method=method,
        by=by,
        via=via,
        recorded_at=at,
    )
    if wants_home:
        record_consent(
            member,
            purpose=PURPOSE_HOME_LOCATION,
            status=GRANTED,
            text_version=consent.get("home_location_text_version") or current_text_version(PURPOSE_HOME_LOCATION),
            method=method,
            by=by,
            via=via,
            recorded_at=at,
        )
    return member, True


EDITABLE_MEMBER_FIELDS = (
    "name",
    "phone",
    "country_code",
    "admin1",
    "admin2",
    "village",
    "age_years",
    "date_of_birth",
    "expected_delivery_month",
    "home_latitude",
    "home_longitude",
)


class StaleEdit(Exception):
    """An edit made on an older copy than the server's (design X7)."""


@transaction.atomic
def update_member(
    member: CommunityMember, *, data: dict, by, base_updated_at, edit_client_id=None
) -> tuple[CommunityMember, bool]:
    """Apply an edit. ``(member, applied)``: a replayed edit (its client id is
    the last one applied) is not applied twice. A stale base raises
    ``StaleEdit``; the caller answers with the server's copy."""
    from momcare_platform.core.common import sync  # noqa: PLC0415

    locked = CommunityMember.objects.select_for_update().get(pk=member.pk)
    if edit_client_id is not None and locked.last_edit_client_id == edit_client_id:
        return locked, False
    if locked.is_deidentified:
        raise CommunityError(
            "Her details were removed when she withdrew consent; they cannot be edited.", "member_deidentified", 409
        )
    if sync.is_stale(locked.updated_at, base_updated_at):
        raise StaleEdit()
    if "home_latitude" in data or "home_longitude" in data:
        lat = data.get("home_latitude", locked.home_latitude)
        lng = data.get("home_longitude", locked.home_longitude)
        check_home_location(lat, lng)
        if lat is not None and not has_consent(locked, PURPOSE_HOME_LOCATION):
            raise CommunityError(
                "Her home's location is kept only with her home_location consent.",
                "home_location_consent_required",
                field="home_latitude",
            )
    fields = []
    for name in EDITABLE_MEMBER_FIELDS:
        if name in data:
            setattr(locked, name, data[name])
            fields.append(name)
    if edit_client_id is not None:
        locked.last_edit_client_id = edit_client_id
        fields.append("last_edit_client_id")
    if fields:
        locked.save(update_fields=[*fields, "updated_at"])
    return locked, True


def assign_member(member: CommunityMember, worker) -> CommunityMember:
    member.assigned_worker = worker
    member.save(update_fields=["assigned_worker", "updated_at"])
    # Review batch 58: her referrals move with her in the field feed (sent to the
    # new worker, ``referrals_removed`` for the one she left).
    CommunityReferral.objects.filter(member=member).update(updated_at=timezone.now())
    return member


def area_payload(member: CommunityMember) -> dict:
    return {
        "country_code": member.country_code,
        "admin1": {"id": member.admin1.pk, "name": member.admin1.name} if member.admin1 else None,
        "admin2": {"id": member.admin2.pk, "name": member.admin2.name} if member.admin2 else None,
        "village": member.village,
    }


def member_payload(member: CommunityMember, *, last_visit_at=None) -> dict:
    """The NGO's own record of her, field by field. Never her app account
    (only whether one is linked) and nothing from any hospital."""
    worker = member.assigned_worker
    return {
        "id": str(member.pk),
        "name": member.name,
        "phone": member.phone,
        "area": area_payload(member),
        "age_years": member.age_years,
        "date_of_birth": member.date_of_birth,
        "expected_delivery_month": member.expected_delivery_month.strftime("%Y-%m")
        if member.expected_delivery_month
        else None,
        "home_location": (
            {"latitude": member.home_latitude, "longitude": member.home_longitude}
            if member.home_latitude is not None
            else None
        ),
        "assigned_worker": {"id": str(worker.pk), "name": worker.full_name or worker.email} if worker else None,
        "app_linked": member.user_id is not None,
        "status": member.status,
        "deidentified": member.is_deidentified,
        "last_visit_at": last_visit_at,
        "created_at": member.created_at,
        "updated_at": member.updated_at,
    }


# ── Linking her app (a six-digit code she enters) ───────────────────────────


def _code_hash(code: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"community-link:{code}".encode(), hashlib.sha256).hexdigest()


def issue_link_code(member: CommunityMember) -> tuple[str, datetime]:
    """A fresh single-use code for her to enter in her app. Only its HMAC is
    stored. Unique among live codes of every NGO (checked under the bypass,
    which returns only a yes/no)."""
    member = CommunityMember.objects.select_for_update().get(pk=member.pk)  # vs a concurrent withdrawal
    if member.is_deidentified:
        raise CommunityError("Her details were removed; she cannot be linked.", "member_deidentified", 409)
    if member.user_id is not None:
        raise CommunityError("Her app is already linked to this record.", "already_linked", 409)
    now = timezone.now()
    for _ in range(20):
        code = f"{secrets.randbelow(1_000_000):06d}"
        digest = _code_hash(code)
        with bypass_rls():
            taken = CommunityMember.objects.filter(link_code_hash=digest, link_code_expires_at__gt=now).exists()
        if not taken:
            break
    else:  # pragma: no cover - a million codes, a handful live at once
        raise CommunityError("Could not make a code; try again.", "code_unavailable", 503)
    expires = now + timedelta(minutes=settings.MOMCARE_COMMUNITY_LINK_CODE_MINUTES)
    member.link_code_hash, member.link_code_expires_at = digest, expires
    member.save(update_fields=["link_code_hash", "link_code_expires_at", "updated_at"])
    return code, expires


def link_by_code(user, code: str) -> CommunityMember:
    """She entered a worker's code in her app: her account is linked to that
    NGO record. Under the bypass (she has no NGO tenant) and filtered on the
    code's hash; the code is spent whatever happens next -- the refusal is
    raised only once the spend has committed (raised inside the transaction,
    it rolled the spend back and the code stayed live)."""
    code = (code or "").strip()
    if not (len(code) == 6 and code.isdigit()):
        raise CommunityError("Enter the six-digit code your health worker showed you.", "invalid_code", field="code")
    now = timezone.now()
    conflict = withdrawn = False
    with transaction.atomic(), bypass_rls():
        member = (
            CommunityMember.objects.select_for_update()
            .select_related("ngo")
            .filter(link_code_hash=_code_hash(code), link_code_expires_at__gt=now)
            .first()
        )
        if member is None:
            raise CommunityError(
                "This code is not valid or has expired. Ask your health worker for a new one.", "invalid_code", 400
            )
        member.link_code_hash, member.link_code_expires_at = "", None
        if member.is_deidentified:  # withdrawn since the code was shown: spent, never linked
            member.save(update_fields=["link_code_hash", "link_code_expires_at", "updated_at"])
            withdrawn = True
        elif CommunityMember.objects.filter(ngo_id=member.ngo_id, user=user).exclude(pk=member.pk).exists():
            member.save(update_fields=["link_code_hash", "link_code_expires_at", "updated_at"])
            conflict = True
        else:
            member.user, member.linked_at = user, now
            member.save(update_fields=["user", "linked_at", "link_code_hash", "link_code_expires_at", "updated_at"])
    if withdrawn:
        raise CommunityError(
            "This code is not valid or has expired. Ask your health worker for a new one.", "invalid_code", 400
        )
    if conflict:
        raise CommunityError(
            "Your app is already linked to another record of this NGO. Ask your health worker.",
            "already_linked",
            409,
        )
    return member


# ── Checklists ──────────────────────────────────────────────────────────────


def _item_error(index: int, message: str) -> CommunityError:
    return CommunityError(f"Item {index + 1}: {message}", "invalid_items", field="items")


def clean_items(items) -> list[dict]:
    """A checklist's items, validated: a unique code, a label, a type and its
    options. ``source`` (optional) names where the question comes from."""
    if not isinstance(items, list) or not items:
        raise CommunityError("A checklist needs at least one item.", "invalid_items", field="items")
    if len(items) > MAX_CHECKLIST_ITEMS:
        raise CommunityError(f"At most {MAX_CHECKLIST_ITEMS} items.", "invalid_items", field="items")
    cleaned, codes = [], set()
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise _item_error(index, "must be an object.")
        code = str(raw.get("code") or "").strip()
        if not code or not code.replace("_", "").isalnum() or len(code) > 40 or code.lower() != code:
            raise _item_error(index, "code: lower-case letters, digits and _ only (at most 40).")
        if code in codes:
            raise _item_error(index, f"code '{code}' is used twice.")
        codes.add(code)
        label = str(raw.get("label") or "").strip()
        if not label or len(label) > 200:
            raise _item_error(index, "label: 1 to 200 characters.")
        kind = raw.get("type")
        if kind not in ITEM_TYPES:
            raise _item_error(index, f"type: one of {', '.join(ITEM_TYPES)}.")
        item: dict = {"code": code, "label": label, "type": kind, "required": bool(raw.get("required", False))}
        if raw.get("label_ur"):
            item["label_ur"] = str(raw["label_ur"]).strip()[:200]
        source = str(raw.get("source") or "").strip()
        if len(source) > 300:
            raise _item_error(index, "source: at most 300 characters.")
        item["source"] = source
        if kind == ITEM_CHOICE:
            choices = raw.get("choices")
            if not isinstance(choices, list) or not 2 <= len(choices) <= MAX_CHOICES:
                raise _item_error(index, f"choices: a list of 2 to {MAX_CHOICES} options.")
            options = [str(c).strip() for c in choices]
            if any(not c or len(c) > 80 for c in options) or len(set(options)) != len(options):
                raise _item_error(index, "choices: distinct options of 1 to 80 characters.")
            item["choices"] = options
        if kind == ITEM_NUMBER:
            low, high = raw.get("min"), raw.get("max")
            for bound in (low, high):
                if bound is not None and (isinstance(bound, bool) or not isinstance(bound, int | float)):
                    raise _item_error(index, "min / max must be numbers.")
            if low is not None and high is not None and low > high:
                raise _item_error(index, "min is above max.")
            item["min"], item["max"] = low, high
            item["unit"] = str(raw.get("unit") or "").strip()[:20]
        cleaned.append(item)
    return cleaned


def _finite(value) -> bool:
    """A 400-digit integer made ``math.isfinite`` raise OverflowError (a 500
    for the whole field batch): too large to be an answer."""
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def clean_answers(checklist: VisitChecklist | None, answers) -> dict:
    """The answers of one visit, checked against the exact checklist version
    the worker used. Unknown codes are refused; a required item must be there."""
    if checklist is None:
        if answers:
            raise CommunityError("Answers need the checklist they belong to.", "invalid_answers", field="answers")
        return {}
    if not isinstance(answers, dict):
        raise CommunityError("Answers are an object of item code -> answer.", "invalid_answers", field="answers")
    items = {item["code"]: item for item in checklist.items}
    unknown = sorted(set(answers) - set(items))
    if unknown:
        raise CommunityError(f"Not on this checklist: {', '.join(unknown)}.", "invalid_answers", field="answers")
    cleaned: dict = {}
    for code, item in items.items():
        value = answers.get(code)
        if value is None:
            if item.get("required"):
                raise CommunityError(f"'{item['label']}' is required.", "invalid_answers", field="answers")
            continue
        kind = item["type"]
        if kind == ITEM_YES_NO and not isinstance(value, bool):
            raise CommunityError(f"'{item['label']}': answer true or false.", "invalid_answers", field="answers")
        if kind == ITEM_CHOICE and value not in item["choices"]:
            raise CommunityError(f"'{item['label']}': choose one of the options.", "invalid_answers", field="answers")
        if kind == ITEM_NUMBER:
            if isinstance(value, bool) or not isinstance(value, int | float) or not _finite(value):
                raise CommunityError(f"'{item['label']}': a number.", "invalid_answers", field="answers")
            if (item.get("min") is not None and value < item["min"]) or (
                item.get("max") is not None and value > item["max"]
            ):
                raise CommunityError(f"'{item['label']}': outside its range.", "invalid_answers", field="answers")
        if kind == ITEM_TEXT and (not isinstance(value, str) or len(value) > MAX_ANSWER_TEXT):
            raise CommunityError(
                f"'{item['label']}': text of at most {MAX_ANSWER_TEXT} characters.",
                "invalid_answers",
                field="answers",
            )
        cleaned[code] = value.strip() if isinstance(value, str) else value
    return cleaned


def create_checklist(ngo, *, name: str, description: str, phase: str, items, by) -> VisitChecklist:
    if phase not in dict(CHECKLIST_PHASE_CHOICES):
        raise CommunityError("Choose antenatal, postnatal or any.", "invalid_phase", field="phase")
    latest = VisitChecklist.objects.filter(ngo=ngo, name=name).order_by("-version").first()
    if latest is not None and latest.status == VisitChecklist.STATUS_DRAFT:
        raise CommunityError(
            "A draft of this checklist already exists; edit it instead.", "draft_exists", status=409, field="name"
        )
    return VisitChecklist.objects.create(
        ngo=ngo,
        name=name,
        description=description,
        phase=phase,
        version=(latest.version + 1) if latest else 1,
        items=clean_items(items),
        created_by=by,
    )


def update_checklist(checklist: VisitChecklist, data: dict) -> VisitChecklist:
    if checklist.status != VisitChecklist.STATUS_DRAFT:
        raise CommunityError(
            "A published checklist is frozen (visits name it). Create a new version instead.", "not_draft", 409
        )
    if "items" in data:
        checklist.items = clean_items(data["items"])
    for name in ("description", "phase"):
        if name in data:
            setattr(checklist, name, data[name])
    checklist.save()
    return checklist


@transaction.atomic
def publish_checklist(checklist: VisitChecklist) -> VisitChecklist:
    if checklist.status != VisitChecklist.STATUS_DRAFT:
        raise CommunityError("Only a draft can be published.", "not_draft", 409)
    now = timezone.now()
    VisitChecklist.objects.filter(
        ngo_id=checklist.ngo_id, name=checklist.name, status=VisitChecklist.STATUS_PUBLISHED
    ).update(status=VisitChecklist.STATUS_RETIRED, retired_at=now, updated_at=now)
    checklist.status, checklist.published_at = VisitChecklist.STATUS_PUBLISHED, now
    checklist.save(update_fields=["status", "published_at", "updated_at"])
    return checklist


def retire_checklist(checklist: VisitChecklist) -> VisitChecklist:
    if checklist.status != VisitChecklist.STATUS_PUBLISHED:
        raise CommunityError("Only a published checklist can be retired.", "not_published", 409)
    checklist.status, checklist.retired_at = VisitChecklist.STATUS_RETIRED, timezone.now()
    checklist.save(update_fields=["status", "retired_at", "updated_at"])
    return checklist


def checklist_payload(checklist: VisitChecklist) -> dict:
    return {
        "id": str(checklist.pk),
        "name": checklist.name,
        "description": checklist.description,
        "phase": checklist.phase,
        "version": checklist.version,
        "status": checklist.status,
        "items": checklist.items,
        "published_at": checklist.published_at,
        "retired_at": checklist.retired_at,
        "created_at": checklist.created_at,
        "updated_at": checklist.updated_at,
    }


# ── Screening (platform safety net only) ────────────────────────────────────

SCREENING_SOURCE = (
    "momcare_model.safety_net platform rules (WHO BP/Hb lines, MEOWS, ADA glucose), no hospital bounds; "
    "gestational age not used (a self-reported month is not dating: Hb uses the 11.0 g/dL line)"
)
SUGGESTED = {
    safety_net.HIGH: {"urgency": "urgent", "text": "Refer today."},
    safety_net.MEDIUM: {"urgency": "routine", "text": "Refer to a health facility."},
}


def evaluate_screening(values: dict) -> tuple[str, list[dict]]:
    """``(level, reasons)`` from the platform table alone. A self-reported
    month is not pregnancy dating, so no gestational age is passed: the net
    then uses its more sensitive Hb line (11.0, safety_net docs)."""
    inputs: dict[str, object] = {
        name: (float(values[name]) if values.get(name) is not None else None) for name in SCREENING_FIELDS
    }
    inputs["glucose_context"] = values.get("glucose_context") or "unknown"
    result = safety_net.evaluate(inputs, gestational_weeks=None)
    reasons = [
        {
            "metric": r["metric"],
            "label": r["label"],
            "value": r["value"],
            "unit": r["unit"],
            "level": r["level"],
            "rule": r["rule"],
            "source": r["source"],
        }
        for r in result["reasons"]
    ]
    return result["level"] or "", reasons


def check_values(values: dict) -> None:
    if not any(values.get(name) is not None for name in SCREENING_FIELDS):
        raise CommunityError("A screening needs at least one measurement.", "empty_screening", field="screening")
    if (values.get("systolic_bp") is None) != (values.get("diastolic_bp") is None):
        raise CommunityError("Blood pressure needs both numbers.", "bp_pair", field="systolic_bp")


def create_screening(
    *,
    ngo_id,
    member: CommunityMember | None,
    worker,
    client_id,
    measured_at,
    values: dict,
    visit=None,
    corrects=None,
    camp=None,
) -> tuple[ScreeningResult, bool]:
    """One screening, levelled by the platform table. ``member`` may be None
    only at a camp (a walk-in without consent: counts only) -- the caller
    (``camps.screen``) holds the camp's own rules."""
    stored = ScreeningResult.objects.filter(ngo_id=ngo_id, worker=worker, client_id=client_id).first()
    if stored is not None:
        return stored, False
    if member is None and camp is None:
        raise CommunityError("Name the woman this screening is for.", "member_required", field="member")
    check_values(values)
    level, reasons = evaluate_screening(values)
    if camp is not None:
        context = ScreeningResult.CONTEXT_CAMP
    elif visit is not None:
        context = ScreeningResult.CONTEXT_HOME_VISIT
    else:
        context = ScreeningResult.CONTEXT_COMMUNITY
    screening = ScreeningResult.objects.create(
        ngo_id=ngo_id,
        member=member,
        home_visit=visit,
        camp=camp,
        context=context,
        worker=worker,
        client_id=client_id,
        measured_at=measured_at,
        glucose_context=(values.get("glucose_context") or "") if values.get("blood_glucose") is not None else "",
        level=level,
        reasons=reasons,
        corrects=corrects,
        **{name: values.get(name) for name in SCREENING_FIELDS},
    )
    return screening, True


def _num(value):
    if value is None:
        return None
    return float(value) if isinstance(value, Decimal) else value


def screening_payload(screening: ScreeningResult) -> dict:
    return {
        "id": str(screening.pk),
        "context": screening.context,
        "home_visit_id": str(screening.home_visit_id) if screening.home_visit_id else None,
        "camp_id": str(screening.camp_id) if screening.camp_id else None,
        "measured_at": screening.measured_at,
        "values": {name: _num(getattr(screening, name)) for name in SCREENING_FIELDS},
        "glucose_context": screening.glucose_context or None,
        "level": screening.level or None,
        "reasons": screening.reasons,
        "suggested_referral": SUGGESTED.get(screening.level),
        "evaluated_with": SCREENING_SOURCE,
        "corrects": str(screening.corrects_id) if screening.corrects_id else None,
        "created_at": screening.created_at,
    }


# ── Home visits ─────────────────────────────────────────────────────────────

# What the field app tells the worker after a danger sign. Our own wording of
# PCPNC C15's two instructions (WHO text is CC BY-NC-SA, design X15), for a
# worker at her side rather than for her; the Urdu is an unreviewed translation.
FIELD_ADVICE = {
    catalogue.SEVERITY_EMERGENCY: {
        "en": "Go to the hospital now, day or night, without waiting. Call an ambulance if she cannot travel safely.",
        "ur": "اسے ابھی ہسپتال لے جائیں، دن ہو یا رات، انتظار نہ کریں۔ اگر وہ محفوظ طریقے سے سفر نہیں کر سکتی تو ایمبولینس بلائیں۔",
    },
    catalogue.SEVERITY_URGENT: {
        "en": "She should see a health worker at a health facility as soon as possible.",
        "ur": "اسے جتنی جلدی ہو سکے کسی مرکزِ صحت میں ہیلتھ ورکر کو دکھائیں۔",
    },
    catalogue.SEVERITY_NONE: {
        "en": "No danger sign reported. Remind her to go at once if any danger sign appears.",
        "ur": "کوئی خطرے کی علامت نہیں بتائی گئی۔ اسے یاد دلائیں کہ کوئی بھی خطرے کی علامت ظاہر ہو تو فوراً جائے۔",
    },
}
FIELD_ADVICE_SOURCE = f"{catalogue.PCPNC} (our wording; not reviewed by an obstetrician; Urdu unreviewed)"


def clean_danger_signs(codes, phase: str) -> tuple[list[str], str]:
    """Codes from the existing catalogue, allowed for the visit's phase
    (antenatal; after the birth her postnatal signs and her baby's)."""
    if codes in (None, ""):
        return [], catalogue.SEVERITY_NONE
    if not isinstance(codes, list) or not all(isinstance(c, str) for c in codes):
        raise CommunityError("danger_signs is a list of sign codes.", "invalid_signs", field="danger_signs")
    allowed = catalogue.allowed_codes(phase)
    wrong = sorted({c for c in codes if c not in allowed})
    if wrong:
        raise CommunityError(
            f"Not a {phase} danger sign: {', '.join(wrong)}.", "sign_not_for_phase", field="danger_signs"
        )
    unique = list(dict.fromkeys(codes))
    return unique, catalogue.worst_severity(unique)


def distance_m(lat1, lng1, lat2, lng2) -> int:
    """Haversine metres (the outreach module's formula, in metres)."""
    r = 6_371_000.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp, dl = p2 - p1, math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)))


def visit_payload(visit: HomeVisit, *, screenings=None, referral_ids=None) -> dict:
    signs = [
        {
            "code": code,
            "label": catalogue.SIGNS_BY_CODE[code].label_en,
            "severity": catalogue.SIGNS_BY_CODE[code].severity,
        }
        for code in visit.danger_signs
        if code in catalogue.SIGNS_BY_CODE
    ]
    worker = visit.worker
    return {
        "id": str(visit.pk),
        "member_id": str(visit.member_id),
        "worker": {"id": str(worker.pk), "name": worker.full_name or worker.email},
        "visited_at": visit.visited_at,
        "checkin": {
            "method": visit.checkin_method,
            "latitude": visit.checkin_latitude,
            "longitude": visit.checkin_longitude,
            "accuracy_m": visit.checkin_accuracy_m,
            "captured_at": visit.checkin_captured_at,
            "distance_from_home_m": visit.distance_from_home_m,
            "far_from_home": visit.far_from_home,
        },
        "checklist": (
            {"id": str(visit.checklist.pk), "name": visit.checklist.name, "version": visit.checklist.version}
            if visit.checklist
            else None
        ),
        "answers": visit.answers,
        "phase": visit.phase,
        "danger_signs": signs,
        "danger_severity": visit.danger_severity,
        "advice": FIELD_ADVICE.get(visit.danger_severity, FIELD_ADVICE[catalogue.SEVERITY_NONE]),
        "outcome": visit.outcome,
        "notes": visit.notes,
        "screenings": [screening_payload(s) for s in (screenings or [])],
        "referral_ids": [str(pk) for pk in (referral_ids or [])],
        "corrects": str(visit.corrects_id) if visit.corrects_id else None,
        "deidentified": visit.deidentified_at is not None,
        "created_at": visit.created_at,
    }


def open_danger_sign_task(visit: HomeVisit) -> None:
    """A danger sign found at home with no referral sent: a coordinator must
    follow it up (she may have refused, or there was no hospital to send to).
    One open task per woman; never an alert (the NGO is not the hospital)."""
    from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415

    member = visit.member
    exists = NgoTask.objects.filter(
        community_member=member, task_type=NgoTask.TYPE_DANGER_SIGN_FOLLOW_UP, status__in=NgoTask.OPEN_STATUSES
    ).exists()
    if exists:
        return
    labels = ", ".join(catalogue.labels(visit.danger_signs))
    NgoTask.objects.create(
        ngo_id=visit.ngo_id,
        task_type=NgoTask.TYPE_DANGER_SIGN_FOLLOW_UP,
        community_member=member,
        title=f"Follow up {member.name or 'a member'}: danger sign at a home visit, no referral sent",
        detail=f"Home visit on {timezone.localtime(visit.visited_at):%d %b %Y}: {labels}.",
        due_at=timezone.now() + (timedelta(hours=2) if visit.danger_severity == "emergency" else timedelta(days=1)),
        assigned_to=None,
    )


def today() -> date:
    return timezone.localdate()
