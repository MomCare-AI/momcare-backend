"""Per-purpose consent (Phase 4, decision D22).

``has_consent(subject, purpose)`` is the one check later phases call before
acting -- family alert emails (Phase 7), document storage (Phase 6), the NGO
band programme (Phase 10), emergency location sharing (Phase 10B). A feature
stays off without a granted consent: no row, or a withdrawn one, is "no".

``record_consent()`` is the one writer, used by her app and by hospital staff
alike, and every change it makes appends a ``PatientConsentEvent``.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.dispatch import Signal
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import (
    CONSENT_GRANTED,
    CONSENT_PURPOSE_CHOICES,
    Patient,
    PatientConsent,
    PatientConsentEvent,
)

logger = logging.getLogger(__name__)

PURPOSES = [code for code, _ in CONSENT_PURPOSE_CHOICES]
PURPOSE_LABELS = dict(CONSENT_PURPOSE_CHOICES)

# Sent after every real change ``record_consent`` makes, inside its
# transaction: ``consent`` (the row, already saved), ``previous_status``.
# Phase 19: a module that must act when a consent is withdrawn (family access
# revokes every grant) listens here -- core never imports modules.
consent_changed = Signal()


def all_text_versions() -> dict[str, list[str]]:
    """purpose -> the text versions she may be shown, the last one current.

    The code's list (``MOMCARE_CONSENT_TEXT_VERSIONS``, wording held in the
    apps) followed, since Phase 20, by the versions a platform admin published
    through the content console (wording held on the server,
    ``GET /api/meta/consent-texts/``). One query. If the content table cannot
    be read, the code's list alone still answers (a consent must never fail
    for want of a newer wording)."""
    try:
        from django.db import transaction  # noqa: PLC0415

        from momcare_platform.core.content.public import consent_version_ids  # noqa: PLC0415

        with transaction.atomic():
            return consent_version_ids()
    except Exception:  # noqa: BLE001
        logger.warning("Could not read the published consent texts; using the code's version list")
        return {purpose: list(ids) for purpose, ids in settings.MOMCARE_CONSENT_TEXT_VERSIONS.items()}


def text_versions(purpose: str) -> list[str]:
    return list(all_text_versions().get(purpose) or [])


def current_text_version(purpose: str) -> str:
    versions = text_versions(purpose)
    return versions[-1] if versions else ""


def _subject_filter(subject) -> Q:
    """Rows that belong to this woman, whichever key they were recorded under:
    her account, her clinical record, or both."""
    if isinstance(subject, Patient):
        condition = Q(patient=subject)
        if subject.user_id:
            condition |= Q(user_id=subject.user_id)
        return condition
    # A user account: her own rows, and any recorded against the clinical
    # record linked to her account.
    return Q(user=subject) | Q(patient__user=subject)


def consents_for(subject):
    """Every consent row of this woman. Read under ``bypass_rls`` because a
    pre-enrolment row belongs to no hospital yet (organization null) and is
    invisible to every tenant session; the filter on her own identity is what
    scopes it. Callers return only her own data to her, or to staff who
    already reached her record through tenant scoping."""
    with bypass_rls():
        return list(
            PatientConsent.objects.filter(_subject_filter(subject))
            .select_related("recorded_by__role")
            .order_by("-changed_at")
        )


def current_state(subject) -> dict[str, PatientConsent | None]:
    """purpose -> her latest consent row (None when never recorded). Where two
    rows exist for one purpose (her account's and her record's, before they
    were linked), the most recent change wins."""
    state: dict[str, PatientConsent | None] = dict.fromkeys(PURPOSES)
    for row in consents_for(subject):  # newest first
        if state.get(row.purpose) is None:
            state[row.purpose] = row
    return state


def has_consent(subject, purpose: str) -> bool:
    """True only when her latest answer for ``purpose`` is "granted".

    ``subject`` is her ``User`` account or her ``Patient`` record. A purpose
    not in D22's list is a programming error, not a "no", so it raises."""
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown consent purpose: {purpose!r}")
    if subject is None:
        return False
    row = current_state(subject)[purpose]
    return row is not None and row.status == CONSENT_GRANTED


def granted_users(user_ids, purpose: str) -> set:
    """The accounts among ``user_ids`` whose latest answer for ``purpose`` is
    "granted" -- ``has_consent(account, purpose)`` for many women in one query
    (a list page). Same rows and same rule: her account's rows and her linked
    record's, newest change wins; read under ``bypass_rls`` like ``consents_for``."""
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown consent purpose: {purpose!r}")
    wanted = {uid for uid in user_ids if uid is not None}
    if not wanted:
        return set()
    latest: dict = {}
    with bypass_rls():
        rows = (
            PatientConsent.objects.filter(Q(user_id__in=wanted) | Q(patient__user_id__in=wanted), purpose=purpose)
            .order_by("-changed_at")
            .values_list("user_id", "patient__user_id", "status")
        )
        for user_id, patient_user_id, status in rows:  # newest first
            for owner in {user_id, patient_user_id} & wanted:
                latest.setdefault(owner, status)
    return {owner for owner, status in latest.items() if status == CONSENT_GRANTED}


@transaction.atomic
def record_consent(
    *,
    purpose: str,
    status: str,
    recorded_by,
    recorded_via: str,
    patient: Patient | None = None,
    user=None,
    text_version: str = "",
    note: str = "",
) -> tuple[PatientConsent, bool]:
    """Set her answer for one purpose. Returns ``(row, changed)``.

    Recording the same status and text version again changes nothing and adds
    no history: the history is of *changes*. A new text version with the same
    status is a change (she agreed to new wording).

    Staff pass ``patient`` (and her linked account comes with it); her app
    passes ``user`` (and her clinical record, if she has one, comes with it).
    """
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown consent purpose: {purpose!r}")
    if patient is None and user is None:
        raise ValueError("A consent needs a patient or a user.")
    text_version = text_version or current_text_version(purpose)

    # Bypass: the row may be a pre-enrolment one (no hospital, invisible to a
    # tenant session), and the lookup is keyed on her own identity.
    with bypass_rls():
        if patient is not None and user is None and patient.user_id:
            user = patient.user
        if patient is None and user is not None:
            patient = Patient.objects.filter(user=user).first()
        organization_id = patient.organization_id if patient is not None else None

        keys = Q()
        if patient is not None:
            keys |= Q(patient=patient)
        if user is not None:
            keys |= Q(user=user)
        rows = list(PatientConsent.objects.select_for_update().filter(keys, purpose=purpose).order_by("-changed_at"))
        row = rows[0] if rows else None
        now = timezone.now()
        if row is None:
            row = PatientConsent(purpose=purpose)
            previous_status = ""
        else:
            previous_status = row.status
            if row.status == status and row.text_version == text_version:
                return row, False
        row.status = status
        row.text_version = text_version
        row.changed_at = now
        row.recorded_by = recorded_by
        row.recorded_via = recorded_via
        # Fill in a missing key, never overwrite one (a row linked to another
        # record would be a data error, not something to paper over).
        if row.patient_id is None and patient is not None and not _taken(PatientConsent, "patient", patient, purpose):
            row.patient = patient
        if row.user_id is None and user is not None and not _taken(PatientConsent, "user", user, purpose):
            row.user = user
        if row.patient_id is not None:
            row.organization_id = organization_id or row.organization_id
        row.save()
        PatientConsentEvent.objects.create(
            consent=row,
            organization_id=row.organization_id,
            purpose=purpose,
            status=status,
            previous_status=previous_status,
            text_version=text_version,
            recorded_by=recorded_by,
            recorded_via=recorded_via,
            note=note,
            created_at=now,
        )
        consent_changed.send(sender=PatientConsent, consent=row, previous_status=previous_status)
    return row, True


def _taken(model, field: str, value, purpose: str) -> bool:
    return model.objects.filter(**{field: value, "purpose": purpose}).exists()


def link_user_consents_to_patient(patient: Patient) -> int:
    """She was just onboarded: consents she gave in the app before she had a
    hospital now belong to her clinical record and her hospital, so the
    hospital can see them. Called from ``onboard_from_join_request`` inside
    its transaction. Returns how many rows were linked.

    A purpose for which her record already has its own row is left as it is;
    ``current_state()`` reads both and the newest answer wins."""
    if not patient.user_id:
        return 0
    linked = 0
    with bypass_rls():
        for row in PatientConsent.objects.select_for_update().filter(user_id=patient.user_id, patient__isnull=True):
            if PatientConsent.objects.filter(patient=patient, purpose=row.purpose).exists():
                continue
            row.patient = patient
            row.organization_id = patient.organization_id
            row.save(update_fields=["patient", "organization", "updated_at"])
            row.events.filter(organization__isnull=True).update(organization_id=patient.organization_id)
            linked += 1
    return linked
