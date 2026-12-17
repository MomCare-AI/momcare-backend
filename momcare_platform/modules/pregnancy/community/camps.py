"""Camp screening records (Phase 22, design N5).

At one of its health camps an NGO's coordinators and field workers measure the
women who come: blood pressure, heart rate, temperature, point-of-care Hb,
glucose. Each measurement set is a ``ScreeningResult(context=camp)``, levelled
like a home screening -- by ``momcare_model.safety_net.evaluate()`` with the
**platform rules only** (WHO BP/Hb lines, MEOWS, ADA glucose; imported, never
retyped), no hospital bounds and no risk model.

**Identity follows consent.** A woman who agrees to the NGO keeping her details
is (or is registered as) a member of its community register with her
``community_outreach`` consent, and her screening names her. A walk-in who does
not is stored **without identity** -- her values count in the camp's figures,
nothing else; no referral can be sent for her (a referral carries her name to a
hospital, which needs her in the register with her consent), so the answer
tells the worker to advise her directly.

**Refer, never send.** A Medium result suggests "Refer to a health facility", a
High one "Refer today" (the Phase 21 mapping, unchanged), with the referral's
fields prefilled for a named woman. A person always presses send
(``POST /api/ngo/referrals/`` with ``screening``). Nothing here is a reading,
nothing reaches a hospital, nothing raises an alert.

Not reviewed by an obstetrician: the severity mapping and every threshold
reused here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db.models import Count, Q

from momcare_model import safety_net
from momcare_platform.modules.pregnancy.community import services
from momcare_platform.modules.pregnancy.community.models import (
    CommunityMember,
    CommunityReferral,
    ScreeningResult,
)
from momcare_platform.modules.pregnancy.community.services import CommunityError

# A camp's measurements are taken during the camp. Two hours either side
# covers set-up before the advertised start and a queue that runs over
# (builder's call): a value timed far outside the camp is a mistake in the
# app's clock or the wrong camp, and is refused rather than miscounted.
CAMP_SLACK = timedelta(hours=2)

WALK_IN_ADVICE = (
    "She is not in your register, so no referral can be sent for her. Tell her where to go and how soon; "
    "with her consent, register her first to send one."
)


def check_camp(camp, measured_at: datetime) -> None:
    from momcare_platform.modules.pregnancy.outreach.models import HealthCamp  # noqa: PLC0415

    if camp.status == HealthCamp.STATUS_CANCELLED:
        raise CommunityError("This camp was cancelled.", "camp_cancelled", 409, field="camp")
    if not (camp.starts_at - CAMP_SLACK <= measured_at <= camp.ends_at + CAMP_SLACK):
        raise CommunityError(
            "measured_at must fall during the camp (up to two hours either side of its times).",
            "outside_camp",
            field="measured_at",
        )


def screen(
    camp,
    *,
    worker,
    client_id,
    measured_at: datetime,
    values: dict,
    member: CommunityMember | None = None,
    corrects: ScreeningResult | None = None,
) -> tuple[ScreeningResult, bool]:
    """One woman's measurements at ``camp``. ``(screening, created)``; a
    replayed client id returns the stored row. ``member`` None = an
    anonymous walk-in."""
    stored = ScreeningResult.objects.filter(ngo_id=camp.ngo_id, worker=worker, client_id=client_id).first()
    if stored is not None:
        return stored, False
    check_camp(camp, measured_at)
    if member is not None and not services.outreach_consent_held(member):
        raise CommunityError(
            "Her consent to the NGO keeping her details is not granted: record her as a walk-in (no identity).",
            "consent_withdrawn",
            409,
            field="member",
        )
    if corrects is not None and (corrects.camp_id != camp.pk or corrects.member_id != (member.pk if member else None)):
        raise CommunityError("A correction names a screening of the same woman at this camp.", "bad_correction")
    return services.create_screening(
        ngo_id=camp.ngo_id,
        member=member,
        worker=worker,
        client_id=client_id,
        measured_at=measured_at,
        values=values,
        camp=camp,
        corrects=corrects,
    )


def result_data(screening: ScreeningResult) -> dict:
    """What the app or portal shows once a camp screening is stored (the same
    for a replay): the level, the rules crossed, what to do, and -- for a named
    woman with a Medium or High result -- the referral's fields to send."""
    suggested = services.SUGGESTED.get(screening.level)
    data: dict = {
        "level": screening.level or None,
        "reasons": screening.reasons,
        "suggested_referral": suggested,
        "walk_in": screening.member_id is None,
        "referral_prefill": None,
        "advice": None,
    }
    if suggested is None:
        return data
    if screening.member_id is None:
        data["advice"] = WALK_IN_ADVICE
        return data
    data["referral_prefill"] = {
        "member": str(screening.member_id),
        "screening": str(screening.pk),
        "urgency": suggested["urgency"],
        "note": f"{suggested['text']} Screened at a camp.",
    }
    return data


def screening_row(screening: ScreeningResult) -> dict:
    """One camp screening in the NGO's list: its values and level, who was
    screened (a register member's id and name, or a walk-in), who measured, and
    the referral sent on it (status only)."""
    member = screening.member
    referral = next(iter(screening.referrals.all()), None) if screening.member_id else None
    return {
        **services.screening_payload(screening),
        "member": ({"id": str(member.pk), "name": member.name or "(de-identified)"} if member is not None else None),
        "walk_in": member is None,
        "measured_by": screening.worker.full_name or screening.worker.email,
        "referral": (
            {"id": str(referral.pk), "status": referral.status, "urgency": referral.urgency}
            if referral is not None
            else None
        ),
    }


def effective(queryset):
    """Screenings that no later row corrects (a correction replaces the row it
    names, so counting both would count one woman twice)."""
    return queryset.filter(corrections__isnull=True)


def summary(camp_screenings, referrals) -> dict:
    """The camp report's screening figures (design N5): screened, out of range
    (Medium or High), referred and how many ended enrolled -- each a count of
    people, so 1-4 is shown as "<5" (the NGO reports' rule). Two aggregate
    queries whatever the size of the camp."""
    from momcare_platform.modules.pregnancy.outreach.services import people  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.outreach.surveys import protected_counts  # noqa: PLC0415

    counts = effective(camp_screenings).aggregate(
        screened=Count("pk"),
        registered=Count("pk", filter=Q(member__isnull=False)),
        walk_in=Count("pk", filter=Q(member__isnull=True)),
        out_of_range=Count("pk", filter=Q(level__in=[safety_net.MEDIUM, safety_net.HIGH])),
        high=Count("pk", filter=Q(level=safety_net.HIGH)),
    )
    sent = referrals.aggregate(
        referred=Count("pk", filter=~Q(status=CommunityReferral.STATUS_CANCELLED)),
        enrolled=Count("pk", filter=Q(status=CommunityReferral.STATUS_ENROLLED)),
    )
    return {
        "screened": people(counts["screened"]),
        # The parts add up to the exact total: a lone "<5" part was the total
        # minus the other (review batch 42), so they are protected together.
        **protected_counts({"registered_women": counts["registered"], "walk_ins": counts["walk_in"]}),
        "out_of_range": people(counts["out_of_range"]),
        "refer_today": people(counts["high"]),
        "referred": people(sent["referred"]),
        "enrolled": people(sent["enrolled"]),
        "evaluated_with": services.SCREENING_SOURCE,
    }


def camp_summary(camp) -> dict:
    return summary(
        ScreeningResult.objects.filter(camp=camp),
        CommunityReferral.objects.filter(screening__camp=camp),
    )
