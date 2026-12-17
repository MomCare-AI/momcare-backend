"""Recording a symptom report and raising its alert (MC-026, D19)."""

from __future__ import annotations

import logging
from decimal import Decimal

from django.db import transaction

from momcare_platform.core.common import sync
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert
from momcare_platform.modules.pregnancy.symptoms import catalogue
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport
from momcare_platform.modules.pregnancy.vitals.api.serializers import VITAL_FIELDS
from momcare_platform.modules.pregnancy.vitals.services import latest_readings

logger = logging.getLogger(__name__)

ALERT_LEVEL = {
    catalogue.SEVERITY_EMERGENCY: Alert.LEVEL_HIGH,
    catalogue.SEVERITY_URGENT: Alert.LEVEL_MEDIUM,
}


def vitals_snapshot(pregnancy) -> dict | None:
    """Her latest reading as it stood when she reported -- the values, when it
    was taken, and the level it was scored at. None when there is no reading
    yet: absent is not normal."""
    reading = latest_readings(pregnancy)
    if reading is None:
        return None
    assessment = reading.risk_assessments.order_by("-assessed_at").first()
    values = {}
    for name in VITAL_FIELDS:
        value = getattr(reading, name, None)
        if value is None:
            continue
        values[name] = str(value) if isinstance(value, Decimal) else value
    return {
        "reading_id": str(reading.pk),
        "recorded_at": reading.recorded_at.isoformat(),
        "source": reading.source,
        "values": values,
        "final_risk_level": assessment.final_risk_level if assessment else None,
    }


REASON_MAX = 255  # Alert.reason_text


def alert_reason(codes: list[str]) -> str:
    """Her signs, then her baby's (Phase 18: a newborn sign is reported on her
    pregnancy, worded "Newborn: ..." so the care team knows whose it is)."""
    hers = catalogue.worst_first([c for c in codes if c not in catalogue.NEWBORN_CODES])
    baby = catalogue.worst_first([c for c in codes if c in catalogue.NEWBORN_CODES])
    parts = []
    if hers:
        parts.append(f"Reported danger sign: {', '.join(catalogue.labels(hers))}")
    if baby:
        parts.append(f"Newborn: {', '.join(catalogue.labels(baby))}")
    # The alert's reason holds 255 characters (review batch 54: a baby's sign
    # listed after five of hers was cut away). Signs are worst first, and when
    # both do not fit her list is shortened, never the baby's.
    if hers and baby and len("; ".join(parts)) > REASON_MAX:
        room = REASON_MAX - len(parts[1]) - len("...; ")
        parts[0] = f"{parts[0][:room]}..." if room > 0 else ""
    return "; ".join(p for p in parts if p)[:REASON_MAX]


def _adds_a_sign(pregnancy, codes: list[str]) -> bool:
    """Whether this report names a danger sign the live symptom alert has not
    had yet. Review batch 54: a new sign (her baby's fits after her own
    bleeding was acknowledged) folded into the acknowledged alert and reached
    nobody; the same sign reported again still folds in quietly."""
    live = Alert.objects.filter(
        pregnancy=pregnancy, source=Alert.SOURCE_SYMPTOM, status__in=Alert.LIVE_STATUSES
    ).first()
    if live is None:
        return False
    before: set[str] = set()
    for signs in SymptomReport.objects.filter(alert=live).values_list("signs", flat=True):
        before.update(signs or [])
    return any(c not in before and catalogue.worst_severity([c]) in ALERT_LEVEL for c in codes)


class SignNotForPhase(ValueError):
    def __init__(self, codes: list[str], phase: str):
        super().__init__(
            f"Not a sign for {'after the birth' if phase == catalogue.POSTNATAL else 'pregnancy'}: {', '.join(codes)}."
        )
        self.codes = codes
        self.phase = phase


@transaction.atomic
def file_report(pregnancy, *, signs: list[str], note: str, by, client_id=None) -> tuple[SymptomReport, bool]:
    """Her app's report: ``create_report``, or for a replayed ``client_id`` the
    stored report with nothing raised or sent again. Returns ``(report, created)``."""
    if client_id is None:
        return create_report(pregnancy, signs=signs, note=note, by=by), True
    return sync.find_or_create(
        SymptomReport,
        lookup={"pregnancy": pregnancy, "client_id": client_id},
        create=lambda: create_report(pregnancy, signs=signs, note=note, by=by, client_id=client_id),
    )


def create_report(pregnancy, *, signs: list[str], note: str, by, client_id=None) -> SymptomReport:
    """Store the report; a danger sign raises (or sharpens) the symptom alert.

    The risk level is never touched (D19). Without a danger sign the care team
    still hears, in the portal, so a note in her own words is never lost.
    """
    patient = pregnancy.patient
    codes = list(dict.fromkeys(signs))  # keep her order, drop repeats
    # Phase 18: the list she may report from depends on the episode's phase.
    allowed = catalogue.allowed_codes(pregnancy.phase)
    wrong = [c for c in codes if c not in allowed]
    if wrong:
        raise SignNotForPhase(wrong, pregnancy.phase)
    severity = catalogue.worst_severity(codes)
    report = SymptomReport.objects.create(
        organization_id=patient.organization_id,
        patient=patient,
        pregnancy=pregnancy,
        signs=codes,
        note=note.strip(),
        severity=severity,
        vitals_snapshot=vitals_snapshot(pregnancy),
        reported_by=by,
        client_id=client_id,
    )
    if severity in ALERT_LEVEL:
        report.alert = raise_source_alert(
            pregnancy,
            source=Alert.SOURCE_SYMPTOM,
            level=ALERT_LEVEL[severity],
            reason=alert_reason(codes),
            actor=by,
            renotify=_adds_a_sign(pregnancy, codes),
        )
        report.save(update_fields=["alert"])
    if severity in ALERT_LEVEL and report.alert is None:
        # No alert was raised: the episode ended while she was reporting (a
        # discharge committed between her request and the alert's lock). Her
        # advice still says her care team was told, so they are -- in the
        # portal, as for a sign without an alert, worded as the danger it is.
        what = ", ".join(catalogue.labels(codes))
        notify(
            recipients.care_team(pregnancy),
            notification_type=Notification.TYPE_SYMPTOM_REPORTED,
            text=f"Danger sign reported by {patient.full_name} after her episode ended: {what}. Contact her now.",
            target_kind=Notification.TARGET_SYMPTOM_REPORT,
            target_id=report.pk,
        )
    elif severity not in ALERT_LEVEL:
        what = ", ".join(catalogue.labels(codes)) or "a note"
        notify(
            recipients.care_team(pregnancy),
            notification_type=Notification.TYPE_SYMPTOM_REPORTED,
            text=f"{patient.full_name} reported how she is feeling: {what}.",
            target_kind=Notification.TARGET_SYMPTOM_REPORT,
            target_id=report.pk,
        )
    # Her own feed: what she sent, and what to do now.
    notify(
        recipients.patient_user(patient),
        notification_type=Notification.TYPE_SYMPTOM_RECEIVED,
        # Phase 20: the advice she reads, in its published wording if any.
        text=catalogue.advice_for(codes, severity, _her_display())["en"],
        target_kind=Notification.TARGET_SYMPTOM_REPORT,
        target_id=report.pk,
    )
    return report


def _her_display():
    """The published danger-sign wording; the code's if it cannot be read (a
    danger-sign report must never fail over wording)."""
    from django.db import transaction  # noqa: PLC0415

    from momcare_platform.modules.pregnancy.symptoms import content  # noqa: PLC0415

    try:
        with transaction.atomic():
            return content.display()
    except Exception:  # noqa: BLE001
        logger.warning("Could not read the danger-sign wording overrides; using the code's")
        return None
