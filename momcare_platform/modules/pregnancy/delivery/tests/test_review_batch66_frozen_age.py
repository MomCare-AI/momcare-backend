"""Review batch 66: gestational age stops at the birth everywhere.

* The reminders page counted her weeks on past the birth (a woman delivered
  at 39 weeks read "41w" two weeks later).
* The patient-list export did the same.
* The weight-gain chart plotted postnatal weights against the IOM pregnancy
  band, as weeks of pregnancy that never happened.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.delivery.tests.conftest import record_birth
from momcare_platform.modules.pregnancy.reports.patient_list import patient_rows
from momcare_platform.modules.pregnancy.reports.scope import ReportScope
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit

pytestmark = pytest.mark.django_db


def _birth_two_weeks_ago(client, clinic):
    record_birth(client, clinic, hours_ago=14 * 24, weeks=41)  # EDD set so today is 41w: born at 39w
    return clinic.pregnancy


def test_reminders_show_her_age_at_the_birth(client, clinic):
    pregnancy = _birth_two_weeks_ago(client, clinic)
    response = client.get(f"/api/pregnancies/{pregnancy.pk}/reminders/", **clinic.provider_auth)
    assert response.status_code == 200, response.content
    assert response.json()["gestational_age"]["weeks"] == 39


def test_the_patient_list_export_shows_her_age_at_the_birth(client, clinic):
    _birth_two_weeks_ago(client, clinic)
    rows = patient_rows(ReportScope(clinic.a.org.pk, None), today=timezone.localdate())
    mine = next(row for row in rows if row[1] == clinic.patient.first_name and row[2] == clinic.patient.last_name)
    assert mine[9].startswith("39w"), mine


def test_postnatal_weights_are_not_plotted_on_the_pregnancy_band(client, clinic):
    pregnancy = _birth_two_weeks_ago(client, clinic)
    Pregnancy.objects.filter(pk=pregnancy.pk).update(height_cm=Decimal("160"), pre_pregnancy_weight_kg=Decimal("58"))
    common = {
        "organization": clinic.a.org,
        "patient": clinic.patient,
        "pregnancy": pregnancy,
        "location": clinic.location,
        "recorded_by": clinic.provider,
    }
    anc = ClinicalVisit.objects.create(
        kind=ClinicalVisit.KIND_ANC, visited_at=timezone.now() - timedelta(days=30), weight_kg=Decimal("68"), **common
    )
    ClinicalVisit.objects.create(
        kind=ClinicalVisit.KIND_PNC, visited_at=timezone.now() - timedelta(days=3), weight_kg=Decimal("63"), **common
    )
    response = client.get(f"/api/pregnancies/{pregnancy.pk}/weight-gain/", **clinic.provider_auth)
    assert response.status_code == 200, response.content
    assert [p["visit_id"] for p in response.json()["points"]] == [str(anc.pk)]
