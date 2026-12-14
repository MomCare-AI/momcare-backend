"""Review batch 26: a hospital admin edits or deletes only her own hospital's entries.

Failed before the fix: after a transfer her record carries notes written at the
sending hospital, and the receiving hospital's admin could rewrite or delete
them (the delete is physical).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.locations.services import ensure_default_location
from momcare_platform.core.monitoring.api.tests.test_monitoring_notes import (  # noqa: F401 -- fixture
    make_note,
    note_detail_url,
    patient_for,
)
from momcare_platform.core.monitoring.models import MonitoringNote
from momcare_platform.core.patients.models import Patient

pytestmark = pytest.mark.django_db


def _move(patient, hospital):
    """What an accepted transfer does to her row."""
    branch = ensure_default_location(hospital.org)
    Patient.objects.filter(pk=patient.pk).update(location=branch, organization=hospital.org, mrn=None)


def test_the_receiving_admin_cannot_rewrite_or_delete_the_senders_note(client, make_hospital, patient_for, auth):  # noqa: F811
    sender, receiver = make_hospital("Sender Notes"), make_hospital("Receiver Notes")
    patient = patient_for(sender)
    theirs = make_note(patient, sender.admin, text="Written at the sender.")
    _move(patient, receiver)
    headers = auth(receiver.admin.email)

    assert client.get(note_detail_url(theirs.id), **headers).status_code == 200  # still readable
    edit = client.patch(
        note_detail_url(theirs.id), data={"note": "Changed"}, content_type="application/json", **headers
    )
    assert edit.status_code == 403
    assert client.delete(note_detail_url(theirs.id), **headers).status_code == 403
    theirs.refresh_from_db()
    assert theirs.note == "Written at the sender."


def test_the_admin_still_manages_her_own_staffs_notes(client, make_hospital, make_staff, patient_for, auth):  # noqa: F811
    from django.conf import settings  # noqa: PLC0415

    hospital = make_hospital("Own Notes")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@ownnotes.test")
    note = make_note(patient_for(hospital), nurse)
    assert client.delete(note_detail_url(note.id), **auth(hospital.admin.email)).status_code == 204
    assert not MonitoringNote.objects.filter(pk=note.pk).exists()
