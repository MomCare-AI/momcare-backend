"""Copy each existing single emergency contact into an ``EmergencyContact`` row.

- A ``Patient`` with a contact name or phone gets one primary row on her record.
- A ``PatientProfile`` (her app account, before enrolment) with one gets a
  primary row on her account -- unless that account already has a clinical
  record, whose own copy (above) is the one the hospital keeps.

The old columns are left as they are: they become the mirror of the primary
contact (``patients.emergency_contacts.sync_legacy_fields``). Runs with the RLS
bypass flag, as a schema change over every hospital's rows (see geo.0003).
"""

from django.db import migrations


def _text(value, limit):
    return (value or "").strip()[:limit]


def copy_contacts(apps, schema_editor):
    schema_editor.execute("SET LOCAL app.rls_bypass = 'on'")
    Patient = apps.get_model("patients", "Patient")
    PatientProfile = apps.get_model("patients", "PatientProfile")
    EmergencyContact = apps.get_model("patients", "EmergencyContact")

    rows = []
    for patient in Patient.objects.exclude(emergency_contact_name="", emergency_contact_phone="").iterator():
        if EmergencyContact.objects.filter(patient=patient).exists():
            continue
        rows.append(
            EmergencyContact(
                organization_id=patient.organization_id,
                patient=patient,
                name=_text(patient.emergency_contact_name, 100) or "Emergency contact",
                relation=_text(patient.emergency_contact_relation, 50),
                phone=_text(patient.emergency_contact_phone, 20),
                email=_text(patient.emergency_contact_email, 254),
                is_primary=True,
                order=0,
            )
        )
    enrolled = set(Patient.objects.filter(user__isnull=False).values_list("user_id", flat=True))
    for profile in PatientProfile.objects.exclude(emergency_contact_name="", emergency_contact_phone="").iterator():
        if profile.user_id in enrolled or EmergencyContact.objects.filter(user_id=profile.user_id).exists():
            continue
        rows.append(
            EmergencyContact(
                user_id=profile.user_id,
                name=_text(profile.emergency_contact_name, 100) or "Emergency contact",
                relation=_text(profile.emergency_contact_relation, 50),
                phone=_text(profile.emergency_contact_phone, 20),
                email=_text(profile.emergency_contact_email, 254),
                is_primary=True,
                order=0,
            )
        )
    EmergencyContact.objects.bulk_create(rows, batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("patients", "0028_emergency_contact_row_level_security"),
    ]

    operations = [migrations.RunPython(copy_contacts, migrations.RunPython.noop)]
