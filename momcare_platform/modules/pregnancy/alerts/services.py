"""Raising, escalating, and closing alerts.

The rule this module enforces, above every other: **a live alert always points
at a named recipient.** An alert nobody owns is the failure that alerting was
supposed to prevent, so when a tier has no one in it the alert climbs rather
than going quiet.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from momcare_platform.modules.pregnancy.alerts import escalation
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent

logger = logging.getLogger(__name__)

# Anything above low is worth somebody's time.
ACTIONABLE_LEVELS = ("medium", "high")

_SEVERITY = {"low": 0, "medium": 1, "high": 2}


def _worse(new_level: str, old_level: str) -> bool:
    return _SEVERITY.get(new_level, 0) > _SEVERITY.get(old_level, 0)


# -- Recipients ---------------------------------------------------------------


def _organization_of(alert: Alert):
    return alert.pregnancy.patient.location.organization


def recipients_for_tier(alert: Alert, tier: int) -> list:
    """Who is told at this rung. May legitimately be empty - see ``notify``.

    Review batch 41: a hospital deactivates staff with ``Staff.is_active``
    (the account stays active), so the ward and admin tiers exclude them too;
    before, a departed admin was still emailed and counted as reached."""
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    organization = _organization_of(alert)

    if tier == escalation.TIER_CLINICIAN:
        staff = alert.pregnancy.provider
        # A departed clinician is soft-deleted, so the pregnancy still *looks*
        # assigned. Treating that as a valid recipient would route a critical
        # alert to nobody and mark it delivered.
        if staff and staff.is_active and staff.user and staff.user.is_active:
            return [staff.user]
        return []

    if tier == escalation.TIER_WARD:
        return list(
            User.objects.filter(
                organization=organization,
                is_active=True,
                role__code__in=[
                    settings.ROLE_PROVIDER,
                    settings.ROLE_NURSE,
                    settings.ROLE_CARE_MANAGER,
                ],
            ).exclude(staff__is_active=False),
        )

    return list(
        User.objects.filter(
            organization=organization,
            is_active=True,
            role__code=settings.ROLE_HOSPITAL_ADMIN,
        ).exclude(staff__is_active=False),
    )


def notify(alert: Alert, tier: int, *, cause: str = "raised", told: set | None = None) -> int:
    """Tell everyone at this rung, and write down that we did.

    Returns how many people were reached. Zero is recorded explicitly rather
    than passed over: "nobody was on this rung" is exactly the finding an
    incident review needs, and it is why an empty tier escalates immediately
    instead of waiting out the clock.

    "Reached" means the in-portal alert. Phase 7 adds, through
    ``alerts.notifications.announce``, one in-app notification per recipient
    and, for High alerts and escalations, one email per recipient with the
    proposal-P1 safeguards (switched off unless configured, test inbox outside
    production, one email per alert per person, an outbox row for every
    decision). Commit da94b70 removed the old, unguarded email leg because one
    Resend quota is shared by every hospital; P1 is what lets it return.
    ``cause`` (raised / worsened / escalated) words the notice.
    ``told``: people already told of this change on a lower rung -- counted as
    reached, never told twice (the set is extended with this rung's people).
    """
    recipients = recipients_for_tier(alert, tier)
    if told is not None and recipients:
        reached = len(recipients)
        recipients = [u for u in recipients if u.pk not in told]
        told.update(u.pk for u in recipients)
        if not recipients:
            return reached

    if not recipients:
        AlertEvent.objects.create(
            alert=alert,
            kind=AlertEvent.KIND_NOTIFIED,
            tier=tier,
            detail=f"No recipient at {escalation.tier_label(tier).lower()} - escalating.",
        )
        return 0

    names = ", ".join(u.get_full_name() or u.email for u in recipients[:3])
    if len(recipients) > 3:
        names += f" and {len(recipients) - 3} more"

    AlertEvent.objects.create(
        alert=alert,
        kind=AlertEvent.KIND_NOTIFIED,
        tier=tier,
        detail=f"{escalation.tier_label(tier)}: {names}",
    )
    from momcare_platform.modules.pregnancy.alerts.notifications import announce  # noqa: PLC0415

    announce(alert, tier, recipients, cause=cause)
    return len(recipients)


# -- Raising and closing ------------------------------------------------------

# Steady alerts (D17). Builder's call: a vitals alert closes as "recovered" only
# once the final level has stayed Low for 30 minutes AND across at least 6
# consecutive Low assessments after the newest abnormal reading. Longer than the
# 15-20 minutes the guidelines use to CONFIRM an abnormal value (ACOG PB 222;
# MEWT's 20-minute persistence), so closing is stricter than opening and one
# normal reading cannot clear an alert. A clinician can still resolve it at
# any time.
RECOVERY_MIN_DURATION = timedelta(minutes=30)
RECOVERY_MIN_LOW_READINGS = 6

# MC-013: after a clinician resolves an alert, 48 hours of closer watch.
WATCH_DURATION = timedelta(hours=48)


def _reading_time(assessment) -> datetime:
    reading = assessment.reading
    return reading.recorded_at if reading is not None else assessment.assessed_at


def is_superseded_report_reading(reading, assessment=None) -> bool:
    """A lab-report reading collected before a newer reading of hers. It is scored and kept
    (the assessment says what it found) but it is not a new alarm: the alert would describe
    a moment that has passed, while her newer readings already speak for how she is now."""
    if reading is None or reading.source != reading.SOURCE_LAB_REPORT:
        return False
    newer = (
        type(reading)
        .objects.filter(pregnancy_id=reading.pregnancy_id, recorded_at__gt=reading.recorded_at)
        .exclude(window_quality=reading.QUALITY_EMPTY)
    )
    # Review batch 41: only a newer reading that measured the same thing speaks
    # for how she is now. Before, ANY newer reading counted -- a BP-only visit
    # or an empty band window silenced a report's Hb 6.5, and with no further
    # Hb nobody was alerted. The fields come from the report's own actionable,
    # measured reasons; a report with none keeps the plain rule.
    if assessment is None:
        assessment = reading.risk_assessments.order_by("-assessed_at").first()
    fields = set()
    if assessment is not None:
        metrics = assessment.safety_net_metrics or {}
        for r in assessment.safety_net_reasons or []:
            field = (metrics.get(r.get("metric")) or {}).get("input")
            if field and not r.get("carried_forward"):
                fields.add(field)
    if not fields:
        return newer.exists()
    return all(newer.filter(**{f"{field}__isnull": False}).exists() for field in fields)


def _first_rule(assessment) -> str:
    reasons = assessment.safety_net_reasons or []
    worst = sorted(reasons, key=lambda r: -_SEVERITY.get(r.get("level", "low"), 0))
    if worst:
        return str(worst[0].get("rule", ""))[:255]
    if assessment.model_level in ACTIONABLE_LEVELS:
        return f"Risk model: {assessment.model_level}"
    return ""


def _watch_until(pregnancy):
    """Read fresh: the pregnancy object a reading carries may predate the
    resolution that started the watch."""
    return type(pregnancy).objects.filter(pk=pregnancy.pk).values_list("watch_until", flat=True).first()


def _on_watch(pregnancy) -> bool:
    watch_until = _watch_until(pregnancy)
    return watch_until is not None and watch_until > timezone.now()


def _queue_raisers(pregnancy) -> None:
    """Two raisers for one pregnancy wait for each other here.

    ``select_for_update()`` on the live alert locks nothing while there is no
    live alert yet: two danger-sign reports at once both tried to create one,
    the second hit ``one_live_alert_per_pregnancy_source`` and her report was
    rolled back with a 409. FOR NO KEY UPDATE on the pregnancy row queues them
    (the second then finds the first's alert and folds into it); it does not
    conflict with ``_episode_open``'s FOR KEY SHARE, and orders against
    ``end_episode``'s FOR UPDATE as before."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM patients_pregnancy WHERE id = %s FOR NO KEY UPDATE", [pregnancy.pk])


def _episode_open(pregnancy) -> bool:
    """Is her episode still open, read under a key-share lock on the pregnancy
    row (Phase 18, gap 1 of the design's §1.2).

    ``delivery.services.end_episode`` locks the same row FOR UPDATE and refuses
    while an alert is live. Taking this lock before a *new* alert is created
    orders the two: either the episode ends first (and no alert is raised on an
    ended pregnancy), or the alert commits first (and the discharge sees it
    live and answers 409). FOR KEY SHARE conflicts only with FOR UPDATE, so
    ordinary saves of the pregnancy (a watch starting) never wait on it.

    A row this session cannot read is treated as open: an alert is never
    silenced because its pregnancy could not be read."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT status FROM patients_pregnancy WHERE id = %s FOR KEY SHARE", [pregnancy.pk])
        row = cursor.fetchone()
    return row is None or row[0] == "active"


def _has_new_evidence(assessment) -> bool:
    """Whether this assessment says something a clinician has not already dealt with.

    A carried-forward value (yesterday's glucose, last month's hemoglobin) is
    still part of the risk level, but once a clinician has resolved an alert
    after that value was measured, repeating it on every new reading would
    re-raise the same alert forever. So, after a clinician's resolution:

    - a safety-net breach measured on THIS reading is always new;
    - a carried value is new only if it was measured after the resolution;
    - the model's own Medium/High is new outside the 48-hour watch (as before
      Phase 3), and during it only when it is worse than what was resolved --
      the watch has its own, stricter trigger (any measured net breach).

    Before any resolution, any actionable level is new.
    """
    from momcare_platform.modules.pregnancy.alerts.models import Alert as _Alert  # noqa: PLC0415

    reasons = [r for r in (assessment.safety_net_reasons or []) if r.get("level") in ACTIONABLE_LEVELS]
    model_actionable = assessment.model_level in ACTIONABLE_LEVELS
    last = (
        _Alert.objects.filter(
            pregnancy_id=assessment.pregnancy_id,
            source=_Alert.SOURCE_VITALS,
            status=_Alert.STATUS_RESOLVED,
            resolved_by__isnull=False,
        )
        .order_by("-resolved_at")
        .first()
    )
    if any(not r.get("carried_forward") for r in reasons):
        # Measured on this reading -- unless the reading itself was already
        # there when the clinician resolved: a re-score on demand (POST
        # .../risk/) of a reading they dealt with raised the alert again.
        return last is None or _entered_after(assessment, last.resolved_at)
    if last is None:
        return model_actionable or bool(reasons)
    for reason in reasons:
        measured_at = parse_datetime(reason.get("measured_at") or "")
        if measured_at is None or last.resolved_at is None or measured_at > last.resolved_at:
            return True
    if model_actionable:
        if not _on_watch(assessment.pregnancy):
            return True
        return _worse(assessment.final_risk_level, last.level)
    return False


def _entered_after(assessment, moment) -> bool:
    """Was the scored reading entered after ``moment`` (a resolution, the
    watch's start)? Unknown either way counts as new: never drop an alert."""
    reading = getattr(assessment, "reading", None)
    if moment is None or reading is None or reading.created_at is None:
        return True
    return reading.created_at > moment


def _watch_breach(assessment) -> bool:
    """During a 48-hour watch, any safety-net breach measured on this reading
    (or carried from a test after the resolution) is a High alert (MC-013)."""
    if assessment.safety_net_level not in ACTIONABLE_LEVELS or not _on_watch(assessment.pregnancy):
        return False
    reasons = [r for r in (assessment.safety_net_reasons or []) if r.get("level") in ACTIONABLE_LEVELS]
    watch_until = _watch_until(assessment.pregnancy)
    started = watch_until - WATCH_DURATION
    if any(not r.get("carried_forward") for r in reasons):
        return _entered_after(assessment, started)  # not a re-score of the reading she resolved
    return any((measured := parse_datetime(r.get("measured_at") or "")) is None or measured > started for r in reasons)


def _measured_trigger_metrics(alert: Alert) -> list[str]:
    """The safety-net metrics measured (not carried forward) behind EVERY
    reading that kept this alert going -- from the one that raised it to its
    newest abnormal one.

    Review batch 49: only the alert's current reading was read, and a
    repoint (a newer actionable reading, same or lower level) or a worsening
    swaps it. SpO2 92 raised it, a BP 145/95 reading without SpO2 took its
    place, and six normal BP readings then closed it "recovered" with her
    oxygen never measured again.
    """
    trigger = alert.assessment
    if trigger is None:
        return []
    model = trigger.__class__
    raised = (
        AlertEvent.objects.filter(alert=alert, kind=AlertEvent.KIND_RAISED, reading__isnull=False)
        .values_list("reading__recorded_at", flat=True)
        .first()
    )
    start = raised or alert.raised_at
    end = alert.last_trigger_recorded_at or _reading_time(trigger)
    rows = list(
        model.objects.filter(
            pregnancy_id=alert.pregnancy_id,
            final_risk_level__in=ACTIONABLE_LEVELS,
            reading__recorded_at__gte=start,
            reading__recorded_at__lte=end,
        ).values_list("safety_net_reasons", flat=True)
    )
    rows.append(trigger.safety_net_reasons)
    return sorted({r["metric"] for reasons in rows for r in (reasons or []) if not r.get("carried_forward")})


def _sustained_low(alert: Alert, assessment) -> bool:
    """Has the final level stayed Low long enough, and often enough, to close?

    Only Low readings recorded after the alert's newest abnormal reading count
    -- so a late reading from before it can never close it -- and every
    actionable reading moves that point forward, restarting the count.
    """
    since = alert.last_trigger_recorded_at or alert.raised_at
    lows = assessment.__class__.objects.filter(
        pregnancy_id=alert.pregnancy_id,
        reading__recorded_at__gt=since,
        final_risk_level="low",
    )
    # Review batch 41: a Low counts only if it measured again what raised the
    # alert. A band window with no blood pressure scores Low (the model fills
    # the gap, the net checks only what is present), so six of them closed a
    # severe-BP alert as "recovered" with no BP taken. ``safety_net_metrics``
    # holds only the metrics actually checked. A model-only alert (no measured
    # net reason) keeps the plain rule.
    needed = _measured_trigger_metrics(alert)
    if needed:
        lows = lows.filter(safety_net_metrics__has_keys=needed)
    count = lows.values("reading_id").distinct().count()
    if count < RECOVERY_MIN_LOW_READINGS:
        return False
    newest = lows.order_by("-reading__recorded_at").values_list("reading__recorded_at", flat=True).first()
    return newest is not None and newest - since >= RECOVERY_MIN_DURATION


@transaction.atomic
def sync_alert_for(assessment) -> Alert | None:
    """Bring the pregnancy's **vitals** alert into line with a new assessment.

    Called immediately after scoring, so a dangerous reading raises its alert in
    the same request that recorded it rather than whenever a scheduler wakes.
    Symptom, lab and SOS alerts are never touched here (D19).

    - Actionable, no live alert, and something new to say -> raise one.
    - Worse than the live alert -> sharpen it and re-notify, resetting
      acknowledgement, because a clinician who accepted "medium" has not
      accepted "high".
    - During a 48-hour watch, any safety-net breach is treated as High and
      tiers 1 and 2 are told together.
    - Low -> close as "recovered" only after sustained normal readings
      (``_sustained_low``); one Low reading is not enough, and a reading
      recorded before the alert's newest trigger can never close it.
    """
    pregnancy = assessment.pregnancy
    _queue_raisers(pregnancy)
    live = (
        Alert.objects.select_for_update()
        .filter(pregnancy=pregnancy, source=Alert.SOURCE_VITALS, status__in=Alert.LIVE_STATUSES)
        .first()
    )
    recorded_at = _reading_time(assessment)

    watch = _watch_breach(assessment)
    level = Alert.LEVEL_HIGH if watch else assessment.final_risk_level

    # final_risk_level, not risk_level: the level acted on is the fused one.
    if level not in ACTIONABLE_LEVELS:
        if (
            live
            and recorded_at > (live.last_trigger_recorded_at or live.raised_at)
            and _sustained_low(live, assessment)
        ):
            _close(
                live,
                resolution=Alert.RESOLUTION_RECOVERED,
                detail=(
                    f"Readings stayed low for at least {int(RECOVERY_MIN_DURATION.total_seconds() // 60)} minutes "
                    f"({RECOVERY_MIN_LOW_READINGS}+ readings)."
                ),
                reading=assessment.reading,
                rule="sustained normal",
            )
            return None
        return live

    if is_superseded_report_reading(assessment.reading, assessment):
        return live

    if live is None:
        if not watch and not _has_new_evidence(assessment):
            # Only standing, carried-forward values a clinician has already
            # dealt with: still part of the risk level, not a new alert.
            return None
        if not _episode_open(pregnancy):
            # Phase 18: a reading filed on an ended episode is scored and kept,
            # but raises nothing -- an alert nobody's episode owns would climb
            # the ladder with no end (the assessment still shows the level).
            return None
        return _raise(pregnancy, assessment, level=level, watch=watch)

    if live.last_trigger_recorded_at is None or recorded_at > live.last_trigger_recorded_at:
        live.last_trigger_recorded_at = recorded_at
        live.save(update_fields=["last_trigger_recorded_at", "updated_at"])

    if _worse(level, live.level):
        return _worsen(live, assessment, level=level, watch=watch)

    # Same or improved but still actionable: the alert already covers it. A new
    # row here would be the alert fatigue this design exists to avoid. It is
    # repointed only at a reading at least as new as the one it shows, so the
    # alert never ends up describing an older moment.
    if live.assessment is None or recorded_at >= _reading_time(live.assessment):
        live.assessment = assessment
        live.save(update_fields=["assessment", "updated_at"])
    return live


def _raise(pregnancy, assessment, *, level: str, watch: bool = False) -> Alert:
    alert = Alert.objects.create(
        pregnancy=pregnancy,
        assessment=assessment,
        source=Alert.SOURCE_VITALS,
        level=level,
        tier=escalation.TIER_CLINICIAN,
        last_trigger_recorded_at=_reading_time(assessment),
        raised_during_watch=watch,
    )
    detail = alert.reasons[0] if alert.reasons else assessment.final_risk_level
    if watch:
        detail = f"48-hour watch: {detail}"
    AlertEvent.objects.create(
        alert=alert,
        kind=AlertEvent.KIND_RAISED,
        tier=alert.tier,
        detail=detail[:255],
        reading=assessment.reading,
        rule=_first_rule(assessment),
    )
    if watch:
        _notify_watch_tiers(alert, cause="raised")
    else:
        _notify_or_climb(alert, cause="raised")
    _email_family(alert, reason="raised")
    return alert


def _email_family(alert: Alert, *, reason: str) -> None:
    """Phase 7: her emergency contacts, once per High alert (P1, D22).
    Phase 19: and an in-app notice to the family members following her with
    the alerts view (both checks refuse a mental-health alert first)."""
    from momcare_platform.modules.pregnancy.alerts.notifications import email_family  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.family.services import notify_followers_of_alert  # noqa: PLC0415

    email_family(alert, reason=reason)
    notify_followers_of_alert(alert)


def _worsen(alert: Alert, assessment, *, level: str, watch: bool = False) -> Alert:
    previous = alert.level
    alert.level = level
    alert.assessment = assessment
    # A worse patient is a new question. An acknowledgement of the milder state
    # must not silence the escalation clock for the severe one.
    alert.status = Alert.STATUS_OPEN
    alert.acknowledged_at = None
    alert.acknowledged_by = None
    alert.raised_during_watch = alert.raised_during_watch or watch
    alert.save(
        update_fields=[
            "level",
            "assessment",
            "status",
            "acknowledged_at",
            "acknowledged_by",
            "raised_during_watch",
            "updated_at",
        ],
    )
    reason = alert.reasons[0] if alert.reasons else ""
    prefix = "48-hour watch: " if watch else ""
    AlertEvent.objects.create(
        alert=alert,
        kind=AlertEvent.KIND_WORSENED,
        tier=alert.tier,
        detail=f"{prefix}{previous} -> {level}. {reason}".strip()[:255],
        reading=assessment.reading,
        rule=_first_rule(assessment),
    )
    if watch:
        _notify_watch_tiers(alert, cause="worsened")
    else:
        _notify_every_rung(alert, cause="worsened")
    _email_family(alert, reason="worsened")
    return alert


def _notify_watch_tiers(alert: Alert, *, cause: str) -> None:
    """MC-013: during a watch the assigned clinician AND the clinical team are
    told at once, rather than the team only after the 5-minute clock. The
    alert then sits at tier 2, so the ladder's next rung is the administrator."""
    if alert.tier < escalation.TIER_WARD:
        alert.tier = escalation.TIER_WARD
        alert.last_escalated_at = timezone.now()
        alert.save(update_fields=["tier", "last_escalated_at", "updated_at"])
    # Every rung up to where it stands (review batch 66: at the administrator
    # tier the clinical team in between was skipped).
    _notify_every_rung(alert, cause=cause)


def _notify_every_rung(alert: Alert, *, cause: str) -> None:
    """Every rung from the assigned clinician up to the alert's tier, then on
    up if nobody at all was reached. Review batch 66: a worsening told only
    the current rung, so an alert that had climbed to the administrator and
    then went High reached no clinician -- and the administrator cannot
    acknowledge or resolve it. One critical email per person still holds
    (the outbox dedupe)."""
    reached = 0
    told: set = set()
    for tier in range(escalation.TIER_CLINICIAN, alert.tier):
        reached += notify(alert, tier, cause=cause, told=told)
    if notify(alert, alert.tier, cause=cause, told=told):
        return
    if reached and alert.tier == escalation.MAX_TIER:
        return
    _notify_or_climb(alert, cause=cause, current_tried=True)


def _notify_or_climb(alert: Alert, *, cause: str, current_tried: bool = False) -> None:
    """Notify the current tier; climb straight past it if nobody is there.
    ``current_tried``: the current tier was already notified and was empty.

    Bounded by the height of the ladder, so an organization with no staff at
    all ends at the top rung with the emptiness recorded, rather than looping.
    """
    while alert.tier <= escalation.MAX_TIER:
        if not current_tried and notify(alert, alert.tier, cause=cause):
            return
        current_tried = False
        if alert.tier == escalation.MAX_TIER:
            logger.error(
                "Alert %s has no recipient at any tier for organization %s",
                alert.id,
                _organization_of(alert).id,
            )
            return
        alert.tier += 1
        alert.last_escalated_at = timezone.now()
        alert.save(update_fields=["tier", "last_escalated_at", "updated_at"])
        AlertEvent.objects.create(
            alert=alert,
            kind=AlertEvent.KIND_ESCALATED,
            tier=alert.tier,
            detail=f"Escalated to {escalation.tier_label(alert.tier).lower()} - previous tier empty.",
        )
        # The rungs above were told because nobody was below them.
        cause = "escalated"


def _close(alert: Alert, *, resolution: str, detail: str, actor=None, reading=None, rule: str = "") -> Alert:
    alert.status = Alert.STATUS_RESOLVED
    alert.resolution = resolution
    alert.resolved_at = timezone.now()
    alert.resolved_by = actor
    alert.save(
        update_fields=["status", "resolution", "resolved_at", "resolved_by", "updated_at"],
    )
    AlertEvent.objects.create(
        alert=alert,
        kind=AlertEvent.KIND_RESOLVED,
        tier=alert.tier,
        detail=detail,
        actor=actor,
        reading=reading,
        rule=rule,
    )
    return alert


# -- Alerts from other sources (Phase 8, D19) --------------------------------


@transaction.atomic
def raise_source_alert(
    pregnancy, *, source: str, level: str, reason: str, actor=None, renotify: bool = False
) -> Alert | None:
    """Raise -- or sharpen -- the pregnancy's live alert for a non-vitals source.

    Used by symptom reports (and later SOS). D19: these never touch the risk
    level and never close on their own; only a clinician resolves them. The
    one-live-alert-per-source rule holds here too: a second danger sign while
    the first is still live is added to that alert (and re-notifies only when
    it is worse), rather than opening a second row nobody can tell apart.
    """
    if source == Alert.SOURCE_VITALS:
        raise ValueError("Vitals alerts come only from risk scoring (sync_alert_for).")
    if level not in ACTIONABLE_LEVELS:
        raise ValueError(f"Not an alert level: {level}")
    reason = reason.strip()[:255]
    _queue_raisers(pregnancy)
    live = (
        Alert.objects.select_for_update()
        .filter(pregnancy=pregnancy, source=source, status__in=Alert.LIVE_STATUSES)
        .first()
    )
    if live is None:
        if not _episode_open(pregnancy):
            # Phase 18: every caller (her danger-sign report, her SOS, a
            # screening) starts from her active pregnancy; this only closes the
            # race with a discharge at the same moment. Never an error: an SOS
            # must still reach its responders, only without a hospital alert.
            logger.warning("No %s alert raised: pregnancy %s ended meanwhile", source, pregnancy.pk)
            return None
        alert = Alert.objects.create(
            pregnancy=pregnancy,
            source=source,
            level=level,
            tier=escalation.TIER_CLINICIAN,
            reason_text=reason,
        )
        AlertEvent.objects.create(
            alert=alert, kind=AlertEvent.KIND_RAISED, tier=alert.tier, detail=reason, actor=actor
        )
        _notify_or_climb(alert, cause="raised")
        _email_family(alert, reason="raised")
        return alert

    if reason and reason not in live.reason_text:
        combined = f"{live.reason_text}; {reason}" if live.reason_text else reason
        if len(combined) > 255:
            # The new reason is kept whole and the older text shortened (review
            # batch 54: the cut kept the oldest text, so the sign that made the
            # alert High was never shown on it).
            room = 255 - len(reason) - len("...; ")
            combined = f"{live.reason_text[:room]}...; {reason}" if room > 0 else reason
        live.reason_text = combined[:255]
    if _worse(level, live.level):
        previous = live.level
        live.level = level
        # As for vitals: accepting the milder state is not accepting this one.
        live.status = Alert.STATUS_OPEN
        live.acknowledged_at = None
        live.acknowledged_by = None
        live.save(update_fields=["level", "reason_text", "status", "acknowledged_at", "acknowledged_by", "updated_at"])
        AlertEvent.objects.create(
            alert=live,
            kind=AlertEvent.KIND_WORSENED,
            tier=live.tier,
            detail=f"{previous} -> {level}. {reason}".strip()[:255],
            actor=actor,
        )
        _notify_every_rung(live, cause="worsened")
        _email_family(live, reason="worsened")
        return live
    reopen = renotify and live.status == Alert.STATUS_ACKNOWLEDGED
    if reopen:
        # Review batch 51: a new self-harm answer while the earlier one is
        # acknowledged but not resolved is a new disclosure: it reaches the
        # care team again, like a worsening, instead of folding in silently.
        live.status = Alert.STATUS_OPEN
        live.acknowledged_at = None
        live.acknowledged_by = None
        live.save(update_fields=["reason_text", "status", "acknowledged_at", "acknowledged_by", "updated_at"])
    else:
        live.save(update_fields=["reason_text", "updated_at"])
    # Not a new episode, but the audit trail still shows the second report.
    AlertEvent.objects.create(
        alert=live, kind=AlertEvent.KIND_UPDATED, tier=live.tier, detail=f"Also reported: {reason}"[:255], actor=actor
    )
    if reopen:
        _notify_or_climb(live, cause="raised")
    return live


# -- Responding ---------------------------------------------------------------


def _locked_alert(alert: Alert) -> Alert:
    return Alert.objects.select_for_update(of=("self",)).select_related("pregnancy").get(pk=alert.pk)


@transaction.atomic
def acknowledge_alert(alert: Alert, user) -> Alert:
    """Record that a named person has seen this, and stop the clock.

    Acknowledging does not close the alert. The patient is still outside range;
    what has changed is that somebody is now accountable for her.
    """
    # Re-read under a lock: two clinicians acknowledging at once both saw
    # "open", wrote two events and the later name replaced the first.
    alert = _locked_alert(alert)
    if alert.status != Alert.STATUS_OPEN:
        return alert

    alert.status = Alert.STATUS_ACKNOWLEDGED
    alert.acknowledged_at = timezone.now()
    alert.acknowledged_by = user
    alert.save(update_fields=["status", "acknowledged_at", "acknowledged_by", "updated_at"])
    AlertEvent.objects.create(
        alert=alert,
        kind=AlertEvent.KIND_ACKNOWLEDGED,
        tier=alert.tier,
        detail=f"Acknowledged by {user.get_full_name() or user.email}.",
        actor=user,
    )
    return alert


@transaction.atomic
def resolve_alert(alert: Alert, user, resolution: str = Alert.RESOLUTION_HANDLED) -> Alert:
    """A clinician closes the episode -- and the pregnancy enters a 48-hour
    watch (MC-013), during which any safety-net breach raises a High alert
    to tiers 1 and 2 together. The watch ends on its own when the clock passes
    ``Pregnancy.watch_until``."""
    seen_level = alert.level
    # Pregnancy first, then the alert: the order every raiser takes
    # (``_queue_raisers`` then the live alert). Alert-then-pregnancy (the watch
    # stamp below) deadlocked against a reading or danger sign being scored for
    # her at the same moment, and one of the two requests answered 500.
    _queue_raisers(alert.pregnancy)
    alert = _locked_alert(alert)
    if not alert.is_live:
        return alert
    if alert.level != seen_level:
        # It was sharpened (e.g. to High) since the clinician looked: closing
        # it now would close what they never saw. Left live, at its new level.
        return alert
    closed = _close(
        alert,
        resolution=resolution,
        detail=f"Closed by {user.get_full_name() or user.email}.",
        actor=user,
    )
    pregnancy = alert.pregnancy
    pregnancy.watch_until = (closed.resolved_at or timezone.now()) + WATCH_DURATION
    pregnancy.save(update_fields=["watch_until", "updated_at"])
    return closed


# -- Transfer (Phase 11) -------------------------------------------------------


def reroute_for_transfer(alert: Alert, *, from_name: str, to_name: str, actor=None) -> Alert:
    """She moved hospitals while this alert was live: it becomes the new
    hospital's, starting at its first rung.

    Called inside the acceptance transaction, after her record has moved, so
    ``recipients_for_tier`` already resolves to the receiving hospital. An
    acknowledgement by the sender's clinician does not carry over -- nobody at
    the receiving hospital has seen her yet -- so the alert is open again and
    its ladder clock restarts now (``ladder_started_at``). Her care team was
    cleared by the transfer, so tier 1 is empty and the alert climbs straight
    to the receiver's clinical team, which is the rule for an unowned alert
    (``_notify_or_climb``). The AlertEvent records the hand-over; the earlier
    acknowledgement stays in the alert's own history.
    """
    previous = {"status": alert.status, "tier": alert.tier}
    alert.status = Alert.STATUS_OPEN
    alert.acknowledged_at = None
    alert.acknowledged_by = None
    alert.tier = escalation.TIER_CLINICIAN
    alert.ladder_started_at = timezone.now()
    alert.last_escalated_at = None
    alert.save(
        update_fields=[
            "status",
            "acknowledged_at",
            "acknowledged_by",
            "tier",
            "ladder_started_at",
            "last_escalated_at",
            "updated_at",
        ],
    )
    AlertEvent.objects.create(
        alert=alert,
        kind=AlertEvent.KIND_TRANSFERRED,
        tier=alert.tier,
        detail=(
            f"Transferred from {from_name} to {to_name} (was {previous['status']} at tier "
            f"{previous['tier']}); escalation restarted at the receiving hospital."
        )[:255],
        actor=actor,
    )
    # "raised" wording: for the receiving hospital this is a new alert.
    _notify_or_climb(alert, cause="raised")
    return alert


# -- The sweep ----------------------------------------------------------------


def escalate_due_alerts(now: datetime | None = None) -> int:
    """Climb every open alert that has waited long enough. Returns how many moved.

    Idempotent, and safe to run late: the target tier is computed from the
    clock, so a sweep that missed three runs lands on the correct rung instead
    of stepping up once per late run.

    Only ``open`` alerts are considered - acknowledgement is what stops the
    ladder, because somebody has taken responsibility.
    """
    now = now or timezone.now()
    moved = 0

    # Phase 18: an ended episode climbs nothing. ``end_episode`` refuses while
    # an alert is live, so none can exist from now on; rows left from before
    # that rule stay visible in the portal for a clinician to resolve.
    stranded = Alert.objects.filter(status=Alert.STATUS_OPEN).exclude(pregnancy__status="active").count()
    if stranded:
        logger.warning("%s open alert(s) belong to ended pregnancies; not escalated", stranded)
    candidates = list(
        Alert.objects.filter(status=Alert.STATUS_OPEN, pregnancy__status="active")
        .select_related(
            "pregnancy__patient__location__organization",
            "pregnancy__provider__user",
            "assessment",
        )
        .values_list("pk", flat=True),
    )

    for pk in candidates:
        try:
            moved += _escalate_one(pk, now)
        except Exception:
            # One alert's failure (a notification error) must not roll back every
            # other climb of this run and stop escalation for every hospital.
            logger.exception("Escalating alert %s failed; the sweep goes on", pk)
    return moved


def _escalate_one(pk, now) -> int:
    """One alert's climb in its own savepoint; 1 if it moved."""
    with transaction.atomic():
        # Locked, and skipped if another sweep already holds it. Two runs
        # overlapping — a slow database, a late cron firing on top of the
        # previous one, or a second instance — would otherwise both read the
        # same alert at the same tier, both escalate it, and both notify:
        # duplicate emails and a history that records the climb twice.
        alert = (
            # of=("self",) locks the alert row only. Without it Postgres
            # refuses: select_related spans a nullable foreign key, which is
            # an outer join, and FOR UPDATE cannot apply to its nullable side.
            Alert.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related(
                "pregnancy__patient__location__organization",
                "pregnancy__provider__user",
                "assessment",
            )
            .filter(pk=pk, status=Alert.STATUS_OPEN)
            .first()
        )
        if alert is None:
            return 0

        target = escalation.due_tier(alert.level, alert.escalation_clock_start, now)
        if target <= alert.tier:
            return 0

        skipped_from = alert.tier + 1
        alert.tier = target
        alert.last_escalated_at = now
        alert.save(update_fields=["tier", "last_escalated_at", "updated_at"])
        AlertEvent.objects.create(
            alert=alert,
            kind=AlertEvent.KIND_ESCALATED,
            tier=target,
            detail=f"No response - escalated to {escalation.tier_label(target).lower()}.",
        )
        # Review batch 41: every rung passed on the way is told, not just the
        # one it lands on. An alert sharpened hours after it was raised (or a
        # late sweep) jumps from tier 1 straight to the administrator, and the
        # clinical team -- the people who can act -- were never told.
        for tier in range(skipped_from, target):
            notify(alert, tier, cause="escalated")
        # Review batch 66: an empty landing rung climbs at once, as on the
        # raise path; the sweep wrote "escalating" and then waited out the
        # next rung's clock with nobody told.
        if not notify(alert, target, cause="escalated"):
            _notify_or_climb(alert, cause="escalated", current_tried=True)
    return 1
