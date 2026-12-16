"""Review batch 34: the reminders list keeps her screening record for clinicians.

Failed before the fix: a hospital admin, refused the mental-health screenings
themselves (clinicians only), read in the reminders list which screenings she
had (instrument, date, id) and the clinicians' EPDS actions with their notes.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks
from momcare_platform.modules.pregnancy.mental_health.tests.test_phase18_screening import (
    EPDS_CALM,
    post,
    screenings_url,
)

pytestmark = pytest.mark.django_db
NOTE = "She asked to talk about it at the next visit."


def _epds_row(client, clinic, headers) -> dict:
    response = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/", **headers)
    assert response.status_code == 200, response.content
    return next(r for r in response.json()["reminders"] if r["code"] == "epds_screen")


def test_only_a_clinician_reads_her_screening_record_in_the_reminders(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    deferred = post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/epds_screen/actions/",
        clinic.provider_auth,
        {"action": "deferred", "deferred_until": (timezone.localdate() + timedelta(days=7)).isoformat(), "note": NOTE},
    )
    assert deferred.status_code == 201, deferred.content
    screened = post(
        client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "epds", "answers": EPDS_CALM}
    )
    assert screened.status_code == 201, screened.content
    screening_id = screened.json()["id"]

    clinician = _epds_row(client, clinic, clinic.provider_auth)
    assert [s["id"] for s in clinician["context"]["screenings"]] == [screening_id]
    assert clinician["history"] and clinician["history"][0]["note"] == NOTE

    admin = _epds_row(client, clinic, clinic.admin_auth)
    assert admin["state"] == clinician["state"]  # the state stays: whether a screen is due
    text = str(admin)
    assert screening_id not in text and NOTE not in text and "epds" not in str(admin["context"]).lower()
    assert "screenings" not in admin["context"] and admin["history"] == [] and admin["current_action"] is None
