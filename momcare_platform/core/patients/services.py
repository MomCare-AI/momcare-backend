"""Transactional service functions for patient onboarding."""

from __future__ import annotations

import importlib

from django.apps import apps as django_apps
from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.services import ensure_default_location
from momcare_platform.core.patients.consents import link_user_consents_to_patient
from momcare_platform.core.patients.emergency_contacts import create_initial_contacts, link_user_contacts_to_patient
from momcare_platform.core.patients.models import Patient, PatientJoinRequest, Pregnancy


class OnboardingError(Exception):
    """Raised when a patient cannot be onboarded; message is safe to show a user."""


@transaction.atomic
def onboard_patient(
    *,
    organization,
    patient_data: dict,
    pregnancy_data: dict | None = None,
    location=None,
    first_visit_labs: dict | None = None,
    recorded_by=None,
    emergency_contacts: list[dict] | None = None,
    schedule_summary: bool = True,
) -> Patient:
    """Create a patient and, optionally, her current pregnancy.

    ``schedule_summary=False`` (Phase 23, bulk onboarding): no AI summary is
    asked for here -- without a broker it would run inline, and a file of 200
    women must not make 200 AI calls inside one request; the existing
    ``ai-sweeps`` cron writes them.

    One transaction, so a half-written record is never left behind.

    The location is resolved on the server, never taken from a request body, so
    onboarding cannot place a patient inside another tenant: a ``location`` is
    honoured only when it is an active branch of this very hospital (it comes
    from a join request she sent), and anything else falls back to the
    hospital's default.
    """
    if location is None or location.organization_id != organization.id or not location.is_active:
        location = ensure_default_location(organization)

    # Both stored as NULL when absent, never "" — two patients missing the
    # same optional-but-unique identifier must not collide with each other
    # under its unique constraint.
    national_id = patient_data.get("national_id") or None
    mrn = patient_data.get("mrn") or None

    try:
        patient = Patient.objects.create(
            location=location,
            organization=organization,
            **{**patient_data, "national_id": national_id, "mrn": mrn},
        )
    except IntegrityError as exc:
        # The serializer already checks both of these and returns a proper
        # field error; reaching here means a concurrent request won the race
        # between that check and this write. Surfaced as a clean 400 rather
        # than a 500.
        if "unique_national_id_per_organization" in str(exc):
            raise OnboardingError(
                "A patient with this national ID is already registered at this hospital.",
            ) from None
        if "mrn" in str(exc):
            raise OnboardingError("A patient with this MRN already exists.") from None
        raise

    # Phase 7: her contacts as rows (the legacy single-contact fields, if that
    # is what the form sent, become the primary one).
    create_initial_contacts(patient, emergency_contacts, patient_data)

    if pregnancy_data:
        pregnancy = create_pregnancy(patient=patient, data=pregnancy_data)
        if first_visit_labs:
            record_first_visit_labs(pregnancy=pregnancy, labs=first_visit_labs, recorded_by=recorded_by)

    # core.ai is another core app -- no import-linter concern reaching it
    # directly, unlike modules.pregnancy.vitals elsewhere in this file.
    # Local import purely to avoid a hard top-level circular dependency
    # between core.patients and core.ai (core.ai's own services module
    # imports Patient from here for its select_for_update() lock).
    #
    # Called here, after the pregnancy above, rather than from a Patient
    # post_save signal: a signal fires before this function creates the
    # pregnancy, so the very first summary would always describe a patient
    # onboarded with obstetric data as having none.
    if schedule_summary:
        from momcare_platform.core.ai.services import schedule_patient_summary  # noqa: PLC0415

        schedule_patient_summary(patient)

    return patient


class AlreadyOnboardedError(OnboardingError):
    """She is already some hospital's patient, so no second record may be made."""


@transaction.atomic
def onboard_from_join_request(
    *,
    join_request: PatientJoinRequest,
    organization,
    patient_data: dict,
    pregnancy_data: dict | None,
    decided_by,
    first_visit_labs: dict | None = None,
    emergency_contacts: list[dict] | None = None,
) -> Patient:
    """Saving the onboarding form for a woman who asked to join: the approval.

    One transaction: the Patient (and pregnancy, if any), the link to her login,
    her account joining the hospital, the request closing, and her other open
    requests being withdrawn either all happen or none do.
    """
    applicant = join_request.user

    # Cross-tenant on purpose: the record that already claims her may belong to a
    # DIFFERENT hospital, which a scoped read cannot see. Without bypass_rls this
    # guard would never fire in production -- local and test databases bypass RLS
    # anyway, so no test could show it.
    with bypass_rls():
        # One enrolment of her at a time (review batch 46): two hospitals
        # saving at once deadlocked on her request rows (a 500); locking her
        # account first makes the second wait and then get the clean 409.
        type(applicant).objects.select_for_update().filter(pk=applicant.pk).first()
        if Patient.objects.filter(user=applicant).exists():
            raise AlreadyOnboardedError(
                "This applicant has already been accepted by another hospital and is under their care.",
            )

    patient = onboard_patient(
        organization=organization,
        patient_data=patient_data,
        pregnancy_data=pregnancy_data,
        location=join_request.location,
        first_visit_labs=first_visit_labs,
        recorded_by=decided_by,
        emergency_contacts=emergency_contacts,
    )

    # Link her login to the clinical record now that one exists, and make her
    # account part of the hospital: her token's organization is what scopes her
    # to her own care plan and readings. bypass_rls because her User row has no
    # organization yet, so this hospital's scoped session cannot see it.
    with bypass_rls():
        patient.user = applicant
        patient.save(update_fields=["user", "updated_at"])
        applicant.organization = organization
        applicant.save(update_fields=["organization", "updated_at"])

        # Consents she gave in the app before she had a hospital (D22) now
        # belong to this record, so the hospital can see them (Phase 4).
        link_user_consents_to_patient(patient)
        # Phase 7: so do the emergency contacts she kept in the app.
        link_user_contacts_to_patient(patient)
        # Phase 19: and the birth plan she drafted (core never imports modules).
        importlib.import_module("momcare_platform.modules.pregnancy.companion.services").link_unattached_plan(patient)
        # Review batch 66: an SOS she pressed before any hospital had her joins
        # this one (else her hospital could neither see nor request for her).
        importlib.import_module("momcare_platform.modules.pregnancy.emergencies.services").adopt_open_case(
            patient, by=decided_by
        )
        # Phase 13: a closure request she sent before any hospital had her was the
        # console's to decide (organization NULL). Her hospital decides from now
        # on, as after a transfer; left NULL, the console could close the account
        # of a hospital's enrolled patient and her hospital would never see it.
        django_apps.get_model("privacy", "AccountClosureRequest").objects.filter(
            user=applicant, status="pending", organization__isnull=True
        ).update(organization=organization, updated_at=timezone.now())

        join_request.status = PatientJoinRequest.STATUS_APPROVED
        join_request.patient = patient
        join_request.decided_by = decided_by
        join_request.decided_at = timezone.now()
        join_request.save(update_fields=["status", "patient", "decided_by", "decided_at", "updated_at"])

        # WITHDRAWN, not REJECTED -- those hospitals never said no, and a record
        # claiming they did would be a lie about a decision nobody made. These
        # rows belong to OTHER hospitals, hence the bypass.
        PatientJoinRequest.objects.filter(
            user=applicant,
            status=PatientJoinRequest.STATUS_PENDING,
        ).exclude(pk=join_request.pk).update(
            status=PatientJoinRequest.STATUS_WITHDRAWN,
            decided_at=timezone.now(),
            decision_note="Withdrawn automatically — she was accepted by another hospital.",
        )
    return patient


def record_first_visit_labs(*, pregnancy: Pregnancy, labs: dict, recorded_by=None):
    """Store the booking-visit hemoglobin and glucose as the pregnancy's first
    reading (Phase 3, D20).

    A reading rather than a separate baseline table, so there is one place
    every measured value lives and one carry-forward query finds it, like any
    later lab result; it is scored on save like any other reading. Resolved
    through the app registry, not imported: core must not import modules.
    """
    VitalReading = django_apps.get_model("monitoring", "VitalReading")
    return VitalReading.objects.create(
        pregnancy=pregnancy,
        hemoglobin=labs["hemoglobin"],
        blood_glucose=labs["blood_glucose"],
        glucose_context=labs["glucose_context"],
        source="manual",
        recorded_at=labs.get("measured_at") or timezone.now(),
        recorded_by=recorded_by,
    )


@transaction.atomic
def create_pregnancy(*, patient: Patient, data: dict) -> Pregnancy:
    """Open a pregnancy episode.

    The obstetric-history answers live on the pregnancy itself and default to
    "unknown", so a booking form nobody filled in is distinguishable from one
    answered "no" to everything.
    """
    if patient.pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).exists():
        raise OnboardingError("This patient already has an active pregnancy.")
    # An episode is opened active and ends only through end_episode() (Phase
    # 18): created already "delivered" it had no discharge, no birth record and
    # an unchecked outcome date (review batch 46).
    if data.get("status", Pregnancy.STATUS_ACTIVE) != Pregnancy.STATUS_ACTIVE:
        raise OnboardingError("A pregnancy is opened as active; it ends through the discharge.")
    data = {key: value for key, value in data.items() if key != "outcome_date"}

    pregnancy = Pregnancy.objects.create(patient=patient, **data)

    if pregnancy.edd and pregnancy.edd_source != Pregnancy.EDD_FROM_LMP:
        pregnancy.edd_confirmed_at = timezone.now()
        pregnancy.save(update_fields=["edd_confirmed_at", "updated_at"])

    # Phase 19: a birth plan she drafted in the app joins her new pregnancy
    # (a woman with an app account already linked to this record).
    if patient.user_id:
        importlib.import_module("momcare_platform.modules.pregnancy.companion.services").link_unattached_plan(patient)

    return pregnancy


@transaction.atomic
def deactivate_patient(patient: Patient, *, by=None, reason: str = "") -> Patient:
    """Deactivate a patient — never delete. Clinical records survive."""
    patient.deactivate(by=by, reason=reason)
    # Review batch 65: her booked visits are cancelled (the slot freed, no
    # reminder, no video link for a closed record). Core reaches the module
    # by importlib (import-linter: core never imports modules).
    importlib.import_module("momcare_platform.modules.pregnancy.appointments.services").cancel_upcoming_for_patient(
        patient, reason="Cancelled: her record was closed."
    )
    # core.ai is another core app -- no import-linter concern reaching it
    # directly, unlike modules.pregnancy.vitals elsewhere in this file.
    # Local import purely to avoid a hard top-level circular dependency
    # between core.patients and core.ai (core.ai's own services module
    # imports Patient from here for its select_for_update() lock).
    from momcare_platform.core.ai.services import schedule_patient_summary  # noqa: PLC0415

    schedule_patient_summary(patient, deactivated=True)
    return patient


@transaction.atomic
def reactivate_patient(patient: Patient) -> Patient:
    """Undo a deactivation. Her care team comes back with her, so each member
    must still have room (review batch 46): deactivating her freed the slot,
    it was given to someone else, and reactivating put them over their limit."""
    from momcare_platform.core.staff.models import Staff  # noqa: PLC0415

    pregnancy = patient.pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).first()
    if pregnancy is not None and not patient.is_active:
        ids = [i for i in (pregnancy.provider_id, pregnancy.nurse_id, pregnancy.care_manager_id) if i is not None]
        for staff in Staff.objects.select_for_update().filter(pk__in=ids).order_by("pk"):
            if not staff.has_capacity:
                raise OnboardingError(
                    f"{staff.user.get_full_name() or 'A member of her care team'} has no room for another "
                    "patient. Change her care team, or raise their limit, before reactivating her."
                )
    patient.reactivate()
    return patient
