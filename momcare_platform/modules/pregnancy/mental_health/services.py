"""Recording a screening, its alert, its follow-up, and the care activity (Phase 18, design C4).

- A self-harm answer above zero (EPDS item 10, PHQ-9 item 9) raises the
  ``mental_health`` alert at **High** through ``raise_source_alert`` (D19: no
  risk change, closed only by a clinician; design X2: never emailed to her
  family). Both modes -- her app and a clinician's interview -- raise it.
- A total at or above the instrument's threshold (EPDS 13, PHQ-9 10) raises
  no alert: it puts her on the care activity ``mental_health_follow_up`` until
  a clinician records a follow-up of that screening.
- Nothing here is a diagnosis, and nothing prescribes.
"""

from __future__ import annotations

from django.db import IntegrityError, connection, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from momcare_platform.core.common.obstetrics import episode_phase
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert
from momcare_platform.modules.pregnancy.mental_health import instruments
from momcare_platform.modules.pregnancy.mental_health.models import (
    MentalHealthScreening,
    ScreeningFollowUp,
    positive_screen_q,
)

# What the alert says, everywhere it is shown (staff list, in-app notices,
# the administrator at the top rung): what to do, never what she answered.
ALERT_REASON = "Mental-health screening: a clinician should call her today."


class ScreeningError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field

    def body(self) -> dict:
        body: dict = {"detail": str(self), "code": self.code}
        if self.field:
            body[self.field] = [str(self)]
        return body


def record_screening(
    pregnancy,
    *,
    instrument: str,
    answers,
    mode: str,
    by,
    language: str = "en",
    completed_at=None,
    client_id=None,
) -> tuple[MentalHealthScreening, bool]:
    """Store one completed screening (append-only). Returns (row, created):
    a replay of her app's ``client_id`` returns the stored row unchanged."""
    if client_id is not None:
        # Before the episode check (review batch 51): her app resending a
        # screening it stored before the discharge gets the stored row, not 409.
        existing = MentalHealthScreening.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if existing is not None:
            return existing, False
    if not pregnancy.is_active:
        raise ScreeningError(
            "Screenings are recorded during an open care episode.", code="pregnancy_not_active", status=409
        )
    definition = instruments.INSTRUMENTS.get(instrument)
    if definition is None:
        raise ScreeningError("Unknown questionnaire.", code="unknown_instrument", field="instrument")
    if language not in definition.languages:
        raise ScreeningError(
            f"{definition.short_name} is available in: {', '.join(definition.languages)}. {instruments.LANGUAGE_NOTE}",
            code="language_not_available",
            field="language",
        )
    if client_id is not None:
        existing = MentalHealthScreening.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if existing is not None:
            return existing, False
    try:
        checked = instruments.check_answers(definition, answers)
    except instruments.AnswerError as exc:
        raise ScreeningError(str(exc), code="invalid_answers", field="answers") from None
    total, self_harm = instruments.score(definition, checked)
    completed_at = completed_at or timezone.now()
    birth = pregnancy.birth
    # The phase of the moment it was completed (offline answers keep theirs).
    phase = episode_phase(birth.delivered_at if birth else None, completed_at)

    try:
        with transaction.atomic():
            # Re-read under the alert raisers' key-share lock: a discharge saved
            # meanwhile made raise_source_alert return None, so a self-harm
            # answer was stored with no alert on an ended episode, while she
            # was told her care team would contact her.
            with connection.cursor() as cursor:
                cursor.execute("SELECT status FROM patients_pregnancy WHERE id = %s FOR KEY SHARE", [pregnancy.pk])
                row = cursor.fetchone()
            if row is not None and row[0] != "active":
                raise ScreeningError(
                    "Screenings are recorded during an open care episode.", code="pregnancy_not_active", status=409
                )
            alert = None
            if self_harm > 0:
                alert = raise_source_alert(
                    pregnancy,
                    source=Alert.SOURCE_MENTAL_HEALTH,
                    level=Alert.LEVEL_HIGH,
                    reason=ALERT_REASON,
                    actor=by,
                    renotify=True,
                )
            screening = MentalHealthScreening.objects.create(
                organization_id=pregnancy.patient.organization_id,
                patient_id=pregnancy.patient_id,
                pregnancy=pregnancy,
                phase=phase,
                instrument=instrument,
                mode=mode,
                language=language,
                answers=checked,
                total_score=total,
                self_harm_item_score=self_harm,
                alert=alert,
                submitted_by=by,
                completed_at=completed_at,
                client_id=client_id,
            )
    except IntegrityError:
        # Two copies of one offline submission at once: the other one won.
        existing = MentalHealthScreening.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if client_id is None or existing is None:
            raise
        return existing, False
    return screening, True


@transaction.atomic
def record_follow_up(screening: MentalHealthScreening, *, outcome: str, note: str, by) -> ScreeningFollowUp:
    if outcome not in dict(ScreeningFollowUp.OUTCOME_CHOICES):
        raise ScreeningError("Choose what was done.", code="invalid_outcome", field="outcome")
    return ScreeningFollowUp.objects.create(
        organization_id=screening.organization_id,
        pregnancy_id=screening.pregnancy_id,
        screening=screening,
        outcome=outcome,
        note=note.strip(),
        recorded_by=by,
    )


# ── The care activity ────────────────────────────────────────────────────────


def screenings_needing_follow_up(screenings):
    """Positive screens (threshold or self-harm answer) with no follow-up yet."""
    followed = ScreeningFollowUp.objects.filter(screening=OuterRef("pk"))
    return screenings.filter(positive_screen_q()).exclude(Exists(followed))


def patients_needing_mental_health_follow_up(queryset):
    """``?care_activity=mental_health_follow_up`` and its dashboard count:
    she holds a positive screen nobody has followed up. Not only in her open
    episode (review batch 64): a positive total raises no alert, so nothing
    stopped a discharge, and the need vanished unrecorded. It stays until a
    clinician records a follow-up of that screen."""
    pending = screenings_needing_follow_up(MentalHealthScreening.objects.filter(pregnancy__patient=OuterRef("pk")))
    return queryset.filter(Exists(pending))
