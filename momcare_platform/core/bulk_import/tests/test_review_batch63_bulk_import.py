"""Review batch 63: bulk onboarding.

* A file naming one clinician for more women than they have places fails its
  dry run (each row was checked alone, so the run half-loaded the file).
* The same file is never imported twice (with no MRN or national ID nothing
  collided, so the register doubled).
* Staff invitations go out only once the run has committed.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.core import mail

from momcare_platform.core.bulk_import import services
from momcare_platform.core.bulk_import.tests.test_phase23_bulk_import import (  # noqa: F401 - fixture
    URL,
    hospital,
    patient_file,
    patient_row,
    staff_file,
    upload,
)
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import User

pytestmark = pytest.mark.django_db


def test_a_file_over_a_clinicians_capacity_fails_its_dry_run(client, hospital):  # noqa: F811
    Staff.objects.filter(user=hospital.provider).update(max_patients=1)
    job = upload(client, hospital.headers, "patients", patient_file(patient_row(1), patient_row(2))).json()
    assert job["status"] == "invalid" and job["error_count"] == 1
    rows = {row["row"]: row for row in job["report"]["rows"]}
    assert rows[2]["status"] == "ok"
    assert rows[3]["status"] == "error" and "provider_email" in rows[3]["errors"]


def test_a_file_within_a_clinicians_capacity_passes(client, hospital):  # noqa: F811
    Staff.objects.filter(user=hospital.provider).update(max_patients=2)
    job = upload(client, hospital.headers, "patients", patient_file(patient_row(1), patient_row(2))).json()
    assert job["status"] == "validated"


def test_the_same_file_is_never_imported_twice(client, hospital):  # noqa: F811
    text = patient_file(patient_row(1, mrn="", national_id=""), patient_row(2, mrn="", national_id=""))
    first = upload(client, hospital.headers, "patients", text).json()
    second = upload(client, hospital.headers, "patients", text).json()
    assert client.post(f"{URL}{first['id']}/run/", **hospital.headers).status_code == 200
    again = client.post(f"{URL}{second['id']}/run/", **hospital.headers)
    assert again.status_code == 409 and again.json()["code"] == "already_imported"
    assert Patient.objects.filter(organization=hospital.org).count() == 2


def test_no_invitation_leaves_when_the_run_fails(client, hospital, django_capture_on_commit_callbacks):  # noqa: F811
    job = upload(
        client, hospital.headers, "staff", staff_file("amna.nurse@import.test,Amna,Raza,,nurse,Main Branch")
    ).json()
    assert job["status"] == "validated", job
    mail.outbox.clear()
    with (
        django_capture_on_commit_callbacks(execute=True),
        patch.object(services, "_tell", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError),
    ):
        client.post(f"{URL}{job['id']}/run/", **hospital.headers)
    assert mail.outbox == []
    assert not User.objects.filter(email="amna.nurse@import.test").exists()
