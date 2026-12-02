"""Coordination notes between one NGO and one hospital (Phase 10B).

About exactly one emergency case (that NGO owns it, that hospital is its
hospital) or one band loan (that NGO lent the band to that hospital). Not a
chat: no threads, no third party, nothing on a mother's own loan (her hospital
is not the NGO's business). RLS admits exactly the two tenants on the row;
these helpers resolve the subject from the caller's own side first, so a case
or loan of anyone else is a 404.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications import recipients as notification_recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.emergencies.models import CoordinationNote, EmergencyCase


class NoteError(Exception):
    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Subject:
    ngo_id: Any
    organization_id: Any
    case: EmergencyCase | None = None
    loan_id: Any = None
    loan_ids: tuple = ()


NOT_FOUND = NoteError("Not found.", "not_found", status=404)


def _first(queryset):
    try:
        return queryset.first()
    except DjangoValidationError, ValueError:
        return None


def ngo_subject(ngo_id, *, case_id=None, loan_id=None) -> Subject:
    if bool(case_id) == bool(loan_id):
        raise NoteError("Name one emergency case (case) or one band loan (band_loan).", "subject_required")
    if case_id:
        case = _first(EmergencyCase.objects.filter(pk=case_id, owner_ngo_id=ngo_id))
        if case is None:
            raise NOT_FOUND
        if case.organization_id is None:
            raise NoteError(
                "This case has no hospital yet. Set the destination hospital first.", "no_hospital", status=400
            )
        return Subject(ngo_id=ngo_id, organization_id=case.organization_id, case=case)
    from momcare_platform.modules.pregnancy.bands.models import BandLoan  # noqa: PLC0415

    loan = _first(BandLoan.objects.filter(pk=loan_id, ngo_id=ngo_id))
    if loan is None:
        raise NOT_FOUND
    if loan.borrower_kind != BandLoan.BORROWER_HOSPITAL:
        raise NoteError("Coordination notes are for band loans to a hospital.", "not_a_hospital_loan")
    return Subject(ngo_id=ngo_id, organization_id=loan.borrower_organization_id, loan_id=loan.pk, loan_ids=(loan.pk,))


def hospital_subject(organization_id, *, case_id=None, band_id=None) -> Subject:
    if organization_id is None:
        raise NOT_FOUND
    if bool(case_id) == bool(band_id):
        raise NoteError("Name one emergency case (case) or one band (band).", "subject_required")
    if case_id:
        case = _first(EmergencyCase.objects.filter(pk=case_id, organization_id=organization_id))
        if case is None:
            raise NOT_FOUND
        if case.owner_ngo_id is None:
            raise NoteError("No NGO has accepted this case yet.", "no_responder")
        return Subject(ngo_id=case.owner_ngo_id, organization_id=organization_id, case=case)
    from momcare_platform.modules.pregnancy.bands.models import BandLoan  # noqa: PLC0415

    # The loan rows are the NGO's (RLS hides them from a hospital): looked up
    # under the bypass, keyed on this hospital as the borrower, ids only.
    with bypass_rls():
        try:
            loans = list(
                BandLoan.objects.filter(device_id=band_id, borrower_organization_id=organization_id)
                .order_by("-loaned_at")
                .values_list("pk", "ngo_id", "returned_at")
            )
        except DjangoValidationError, ValueError:
            loans = []
    if not loans:
        raise NOT_FOUND
    open_loan = next((row for row in loans if row[2] is None), None)
    current = open_loan or loans[0]
    return Subject(
        ngo_id=current[1],
        organization_id=organization_id,
        loan_id=open_loan[0] if open_loan else None,
        loan_ids=tuple(row[0] for row in loans),
    )


def notes_for(subject: Subject):
    if subject.case is not None:
        return CoordinationNote.objects.filter(case=subject.case)
    return CoordinationNote.objects.filter(band_loan_id__in=subject.loan_ids)


def add_note(subject: Subject, *, author, side: str, body: str) -> CoordinationNote:
    if subject.case is None and subject.loan_id is None:
        raise NoteError("This band is no longer on loan to your hospital.", "loan_closed")
    name = (author.get_full_name() or author.email)[:130]
    note = CoordinationNote.objects.create(
        ngo_id=subject.ngo_id,
        organization_id=subject.organization_id,
        case=subject.case,
        band_loan_id=subject.loan_id if subject.case is None else None,
        author=author,
        author_name=name,
        side=side,
        body=body.strip(),
    )
    about = "an emergency case" if subject.case is not None else "a band on loan"
    if side == CoordinationNote.SIDE_NGO:
        from momcare_platform.modules.pregnancy.emergencies.services import hospital_people  # noqa: PLC0415

        people = (
            hospital_people(subject.case)
            if subject.case is not None
            else notification_recipients.hospital_admins(subject.organization_id)
        )
    else:
        from momcare_platform.modules.pregnancy.emergencies.services import ngo_members  # noqa: PLC0415

        people = ngo_members([subject.ngo_id])
    target_kind, target_id = (
        (Notification.TARGET_EMERGENCY, subject.case.pk)
        if subject.case is not None
        else (Notification.TARGET_BAND_LOAN, subject.loan_id)
    )
    notify(
        [p for p in people if p.pk != author.pk],
        notification_type=Notification.TYPE_COORDINATION_NOTE,
        text=f"New coordination note about {about} from {name}.",
        target_kind=target_kind,
        target_id=target_id,
    )
    return note
