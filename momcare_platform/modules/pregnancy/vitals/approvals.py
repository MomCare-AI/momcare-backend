"""The approved-model list (Phase 15): a band model, on a named firmware, is
marked validated only with linked evidence.

Two kinds of evidence are accepted:

- ``calibration_report``: the platform's own cuff-calibration report for
  exactly this model and firmware, across every hospital, computed at the
  moment of the decision (``calibration.report``). It must have **passed**
  (ISO 81060-2:2018 criterion 1 for systolic and diastolic, on at least the
  minimum sample); anything else is refused. The report is frozen onto the
  validation, so the decision can be read later exactly as it was made.
- ``published_study``: a published validation of the model (and the
  firmware it was tested on), named in ``evidence_reference`` (authors,
  journal, year, DOI) with the reviewer's note on why it applies.

``DeviceModel.clinically_validated`` / ``validated_firmware`` follow the
active validations (``refresh_model``) and are never API input. Every grant and
revocation writes ``PlatformAuditLog``. **No model is marked validated by
Phase 15 itself**: the list fills as hardware is tested (the runbook,
``docs/band-hardware-runbook.md``).
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.modules.pregnancy.vitals import calibration
from momcare_platform.modules.pregnancy.vitals.models import (
    DeviceCalibrationCheck,
    DeviceModel,
    DeviceModelValidation,
)

MIN_REFERENCE_LENGTH = 20  # a citation, not "see file"
MIN_NOTE_LENGTH = 20


@dataclass
class ApprovalRefused(Exception):
    detail: str
    status: int = 400
    code: str = ""
    report: dict | None = None

    def __str__(self) -> str:
        return self.detail


def refresh_model(model: DeviceModel) -> DeviceModel:
    """Make the catalogue entry say what its active validations say."""
    firmware = sorted(
        set(model.validations.filter(revoked_at__isnull=True).values_list("firmware_version", flat=True))
    )
    model.validated_firmware = firmware
    model.clinically_validated = bool(firmware)
    model.save(update_fields=["validated_firmware", "clinically_validated", "updated_at"])
    return model


def platform_report(model: DeviceModel, firmware: str | None) -> dict:
    """The calibration report across every hospital (the bypass: the checks
    are tenant rows; only aggregate statistics and counts leave here)."""
    with bypass_rls():
        checks = DeviceCalibrationCheck.objects.filter(device_model=model)
        if firmware is not None:
            checks = checks.filter(firmware=firmware)
        return calibration.report(checks, include_hospitals=True)


@transaction.atomic
def grant(
    model: DeviceModel,
    *,
    firmware_version: str,
    evidence_kind: str,
    evidence_reference: str,
    vitals_covered: list[str],
    note: str,
    by,
    request=None,
) -> DeviceModelValidation:
    model = DeviceModel.objects.select_for_update().get(pk=model.pk)
    if not model.is_active:
        raise ApprovalRefused("A retired model cannot be validated. Reactivate it first.", code="model_retired")
    summary: dict = {}
    if evidence_kind == DeviceModelValidation.EVIDENCE_CALIBRATION_REPORT:
        summary = platform_report(model, firmware_version)
        if summary["screening_result"] != calibration.SCREEN_PASS:
            raise ApprovalRefused(
                f"The calibration report for this model and firmware has not passed ({summary['screening_result']}).",
                status=409,
                code="evidence_not_passing",
                report=summary,
            )
    elif evidence_kind == DeviceModelValidation.EVIDENCE_PUBLISHED_STUDY:
        if len(evidence_reference.strip()) < MIN_REFERENCE_LENGTH:
            raise ApprovalRefused(
                "Name the study: authors, journal, year and DOI.", code="evidence_reference_required"
            )
        if len(note.strip()) < MIN_NOTE_LENGTH:
            raise ApprovalRefused("Say why the study applies to this model and firmware.", code="note_required")
    else:
        raise ApprovalRefused("Unknown evidence kind.", code="evidence_kind")
    try:
        with transaction.atomic():
            validation = DeviceModelValidation.objects.create(
                device_model=model,
                firmware_version=firmware_version,
                evidence_kind=evidence_kind,
                evidence_reference=evidence_reference.strip(),
                evidence_summary=summary,
                vitals_covered=vitals_covered,
                note=note.strip(),
                validated_by=by,
            )
    except IntegrityError as exc:
        raise ApprovalRefused(
            "This model and firmware already have an active validation. Revoke it first.",
            status=409,
            code="already_validated",
        ) from exc
    refresh_model(model)
    audit.record(
        actor=by,
        action="device_model.validate",
        target_type=PlatformAuditLog.TARGET_DEVICE_MODEL,
        target_id=model.pk,
        target_label=str(model),
        note=note,
        metadata={
            "validation_id": str(validation.pk),
            "firmware_version": firmware_version,
            "evidence_kind": evidence_kind,
            "screening_result": summary.get("screening_result"),
        },
        request=request,
    )
    return validation


@transaction.atomic
def revoke(validation: DeviceModelValidation, *, reason: str, by, request=None) -> DeviceModelValidation:
    # The model row first, as grant takes it: refresh_model must read the
    # active validations under that lock, or a grant committing meanwhile is
    # written out of the catalogue.
    DeviceModel.objects.select_for_update().filter(pk=validation.device_model_id).first()
    validation = DeviceModelValidation.objects.select_for_update().get(pk=validation.pk)
    if validation.revoked_at is not None:
        raise ApprovalRefused("This validation is already revoked.", status=409, code="already_revoked")
    if len(reason.strip()) < 5:
        raise ApprovalRefused("Give a reason.", code="reason_required")
    validation.revoked_at = timezone.now()
    validation.revoked_by = by
    validation.revoke_reason = reason.strip()
    validation.save(update_fields=["revoked_at", "revoked_by", "revoke_reason"])
    model = refresh_model(validation.device_model)
    audit.record(
        actor=by,
        action="device_model.revoke_validation",
        target_type=PlatformAuditLog.TARGET_DEVICE_MODEL,
        target_id=model.pk,
        target_label=str(model),
        note=reason,
        metadata={"validation_id": str(validation.pk), "firmware_version": validation.firmware_version},
        request=request,
    )
    return validation


def record_catalogue_change(model: DeviceModel, action: str, *, by, request=None, metadata=None) -> None:
    """Audit a plain catalogue create / update / delete (Phase 9: every
    platform-admin action is on record)."""
    audit.record(
        actor=by,
        action=f"device_model.{action}",
        target_type=PlatformAuditLog.TARGET_DEVICE_MODEL,
        target_id=model.pk,
        target_label=str(model),
        metadata=metadata or {},
        request=request,
    )
