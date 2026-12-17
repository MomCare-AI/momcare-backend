"""Emergency contacts (Phase 7, MC-003): several per woman, one primary.

The one writer of ``EmergencyContact`` rows and of the deprecated
``emergency_contact_*`` columns on ``Patient`` / ``PatientProfile``. Those
columns are a mirror of the primary contact (``sync_legacy_fields``), so the
live portal, which still sends and reads them, keeps working:

- a legacy write (onboarding form, patient PATCH, her profile PATCH) becomes
  an edit of the primary contact (``apply_legacy_fields``);
- every contact change re-writes the mirror.

An *owner* is her clinical record (``Patient``) once a hospital has her, else
her app account (``User``). Every query here filters on the owner explicitly
and runs under ``bypass_rls()``: callers reach the owner through tenant
scoping (staff) or through ``request.user`` (her app), and a pre-enrolment row
has no hospital for a tenant session to see.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import EmergencyContact, Patient, PatientProfile

LEGACY_FIELDS = {
    "emergency_contact_name": "name",
    "emergency_contact_relation": "relation",
    "emergency_contact_phone": "phone",
    "emergency_contact_email": "email",
}
CONTACT_FIELDS = ("name", "relation", "phone", "email", "is_primary", "order")


class EmergencyContactError(Exception):
    """A business-rule refusal; the message is safe to show."""


def owner_for_user(user):
    """Her clinical record if a hospital has enrolled her, else her account."""
    with bypass_rls():
        patient = Patient.objects.filter(user=user).first()
    return patient if patient is not None else user


def _owner_filter(owner) -> dict:
    if isinstance(owner, Patient):
        return {"patient": owner}
    return {"user": owner}


def _owner_of(contact: EmergencyContact):
    # Under the bypass: an account not enrolled anywhere is invisible to its own session.
    with bypass_rls():
        return contact.patient if contact.patient_id else contact.user


def contacts_for(owner, *, include_inactive: bool = False):
    with bypass_rls():
        queryset = EmergencyContact.objects.filter(**_owner_filter(owner))
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        return list(queryset.order_by("-is_primary", "order", "created_at"))


def get_contact(owner, contact_id) -> EmergencyContact | None:
    """One of THIS owner's active contacts, or None (another woman's id is the
    same None: the caller answers 404)."""
    with bypass_rls():
        try:
            return EmergencyContact.objects.filter(**_owner_filter(owner), is_active=True, pk=contact_id).first()
        except ValueError, DjangoValidationError:  # a malformed id is just not found
            return None


def primary_contact(owner) -> EmergencyContact | None:
    contacts = contacts_for(owner)
    return next((c for c in contacts if c.is_primary), contacts[0] if contacts else None)


def _organization_id(owner):
    return owner.organization_id if isinstance(owner, Patient) else None


def _demote_others(owner, keep: EmergencyContact) -> None:
    EmergencyContact.objects.filter(**_owner_filter(owner), is_active=True, is_primary=True).exclude(
        pk=keep.pk
    ).update(is_primary=False, updated_at=timezone.now())


def _ensure_one_primary(owner) -> None:
    active = EmergencyContact.objects.filter(**_owner_filter(owner), is_active=True)
    if active.exists() and not active.filter(is_primary=True).exists():
        first = active.order_by("order", "created_at").first()
        assert first is not None  # exists() above
        first.is_primary = True
        first.save(update_fields=["is_primary", "updated_at"])


@transaction.atomic
def create_contact(owner, data: dict) -> EmergencyContact:
    with bypass_rls():
        active = EmergencyContact.objects.filter(**_owner_filter(owner), is_active=True)
        if active.count() >= settings.MOMCARE_MAX_EMERGENCY_CONTACTS:
            raise EmergencyContactError(
                f"A patient can have at most {settings.MOMCARE_MAX_EMERGENCY_CONTACTS} emergency contacts."
            )
        is_first = not active.exists()
        order = data.get("order")
        if order is None:
            order = (active.aggregate(m=Max("order"))["m"] or 0) + (0 if is_first else 1)
        contact = EmergencyContact(
            **_owner_filter(owner),
            organization_id=_organization_id(owner),
            name=data["name"],
            relation=data.get("relation", ""),
            phone=data.get("phone", ""),
            email=data.get("email", "") or "",
            # The first contact is the primary one whatever the request says.
            is_primary=bool(data.get("is_primary")) or is_first,
            order=order,
        )
        if contact.is_primary:
            # Demote before saving: one primary per owner is a unique index.
            EmergencyContact.objects.filter(**_owner_filter(owner), is_active=True, is_primary=True).update(
                is_primary=False, updated_at=timezone.now()
            )
        contact.save()
        sync_legacy_fields(owner)
        return contact


@transaction.atomic
def update_contact(contact: EmergencyContact, data: dict) -> EmergencyContact:
    owner = _owner_of(contact)
    with bypass_rls():
        if data.get("is_primary") is False and contact.is_primary:
            raise EmergencyContactError("Choose another contact as primary instead of un-marking this one.")
        for field in ("name", "relation", "phone", "email", "order"):
            if field in data:
                setattr(contact, field, data[field] if data[field] is not None else "")
        if data.get("is_primary") and not contact.is_primary:
            _demote_others(owner, contact)
            contact.is_primary = True
        contact.save()
        sync_legacy_fields(owner)
        return contact


@transaction.atomic
def remove_contact(contact: EmergencyContact, *, by=None) -> None:
    """Deactivate (never delete). The last active contact stays: a woman must
    always have somebody to call (MC-003)."""
    owner = _owner_of(contact)
    with bypass_rls():
        # Her active contacts locked before counting: two removals at once each
        # saw "one other" and left her with nobody to call.
        active = list(
            EmergencyContact.objects.select_for_update()
            .filter(**_owner_filter(owner), is_active=True)
            .values_list("pk", flat=True)
        )
        if not any(pk != contact.pk for pk in active):
            raise EmergencyContactError(
                "At least one emergency contact is required: add another before removing this one."
            )
        was_primary = contact.is_primary
        contact.is_primary = False
        contact.save(update_fields=["is_primary", "updated_at"])
        contact.deactivate(by=by)
        if was_primary:
            _ensure_one_primary(owner)
        sync_legacy_fields(owner)


def sync_legacy_fields(owner) -> None:
    """Write the primary contact into the deprecated single-contact columns."""
    primary = primary_contact(owner)
    values = {
        legacy: (getattr(primary, field) if primary is not None else "") for legacy, field in LEGACY_FIELDS.items()
    }
    with bypass_rls():
        if isinstance(owner, Patient):
            Patient.objects.filter(pk=owner.pk).update(**values)
            for legacy, value in values.items():
                setattr(owner, legacy, value)
            # Her app profile shows the same contact once she is enrolled.
            if owner.user_id and primary is not None:
                PatientProfile.objects.filter(user_id=owner.user_id).update(**values)
        else:
            PatientProfile.objects.update_or_create(user=owner, defaults=values)


def legacy_values(data: dict) -> dict:
    """The contact fields present in a legacy-shaped payload, renamed."""
    return {field: data[legacy] for legacy, field in LEGACY_FIELDS.items() if legacy in data}


@transaction.atomic
def apply_legacy_fields(owner, data: dict) -> None:
    """A legacy write (``emergency_contact_*`` keys) edits the primary contact,
    or creates it when there is none and a name and phone were given."""
    values = legacy_values(data)
    if not values:
        return
    primary = primary_contact(owner)
    if primary is not None:
        # A blank name, phone or relation never empties the primary contact:
        # there is always somebody to call (MC-003).
        update_contact(primary, {k: v for k, v in values.items() if k not in ("name", "phone", "relation") or v})
    elif values.get("name") and values.get("phone"):
        create_contact(owner, {**values, "is_primary": True})
    else:
        # Half a contact (a name with no phone) is not a contact; the mirror
        # keeps whatever was typed so nothing the form sent is lost.
        with bypass_rls():
            if isinstance(owner, Patient):
                Patient.objects.filter(pk=owner.pk).update(**{k: data[k] for k in LEGACY_FIELDS if k in data})
            else:
                PatientProfile.objects.update_or_create(
                    user=owner, defaults={k: data[k] for k in LEGACY_FIELDS if k in data}
                )


@transaction.atomic
def create_initial_contacts(patient: Patient, contacts: list[dict] | None, legacy: dict) -> None:
    """At onboarding: the ``emergency_contacts`` list if the form sent one,
    else a primary contact from the legacy fields."""
    if contacts:
        for index, item in enumerate(contacts):
            create_contact(patient, {**item, "order": item.get("order", index)})
    else:
        apply_legacy_fields(patient, legacy)


@transaction.atomic
def link_user_contacts_to_patient(patient: Patient) -> int:
    """She was just enrolled: the contacts she kept in her app move onto her
    clinical record (and its hospital). A contact the onboarding form also
    created from the same details is dropped as a duplicate; her own primary
    stays primary. Returns how many rows moved."""
    if not patient.user_id:
        return 0
    with bypass_rls():
        mine = list(EmergencyContact.objects.filter(user_id=patient.user_id, is_active=True))
        if not mine:
            return 0
        existing = list(EmergencyContact.objects.filter(patient=patient, is_active=True))
        keys = {(c.name.strip().lower(), c.phone.strip()) for c in mine}
        for row in existing:
            if (row.name.strip().lower(), row.phone.strip()) in keys:
                row.is_primary = False
                row.save(update_fields=["is_primary", "updated_at"])
                row.deactivate()
        if any(c.is_primary for c in mine):
            EmergencyContact.objects.filter(patient=patient, is_active=True, is_primary=True).update(
                is_primary=False, updated_at=timezone.now()
            )
        for row in mine:
            row.user = None
            row.patient = patient
            row.organization_id = patient.organization_id
            row.save(update_fields=["user", "patient", "organization", "updated_at"])
        # Never past the maximum (review batch 46): the form's contacts plus
        # hers made six of five, and every later add was refused. Hers win;
        # the form's newest extras go first (deactivated, never deleted).
        over = EmergencyContact.objects.filter(patient=patient, is_active=True).count() - (
            settings.MOMCARE_MAX_EMERGENCY_CONTACTS
        )
        if over > 0:
            mine_ids = {c.pk for c in mine}
            extras = (
                EmergencyContact.objects.filter(patient=patient, is_active=True, is_primary=False)
                .exclude(pk__in=mine_ids)
                .order_by("-created_at")[:over]
            )
            for row in list(extras):
                row.deactivate()
        _ensure_one_primary(patient)
    sync_legacy_fields(patient)
    return len(mine)
