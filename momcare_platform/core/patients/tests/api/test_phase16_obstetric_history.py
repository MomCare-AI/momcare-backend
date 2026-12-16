"""Obstetric history and risk flags (Phase 16, design C6) and the pregnancy's
weight-gain baseline (C2): stored on the pregnancy, shown as flags, derived
interval never stored, prefill suggestions never saved, risk engine untouched."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from django.conf import settings

from momcare_platform.conftest import with_onboarding_defaults
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.patients.risk_factors import interpregnancy_interval, whole_months_between

pytestmark = pytest.mark.django_db

PATIENTS = "/api/patients/"
LMP = date.today() - timedelta(weeks=20)


def onboard(client, headers, **pregnancy):
    body = with_onboarding_defaults(
        {
            "first_name": "Rabia",
            "last_name": "Khan",
            "address_line1": "House 12, Street 4",
            "address_line2": "F-7",
            "city": "Islamabad",
            "state": "ICT",
            "postal_code": "44000",
            "country": "Pakistan",
            "pregnancy": {"lmp": LMP.isoformat(), **pregnancy},
        }
    )
    return client.post(PATIENTS, data=json.dumps(body), content_type="application/json", **headers)


@pytest.fixture
def staff(make_hospital, auth):
    hospital = make_hospital("History Hospital")
    other = make_hospital("Elsewhere Hospital")
    return hospital, auth(hospital.admin.email), auth(other.admin.email)


def test_new_history_fields_are_tri_state_and_shown_as_flags(client, staff):
    _h, headers, _o = staff
    previous_birth = LMP - timedelta(days=365)  # 12 months before this pregnancy began
    response = onboard(
        client,
        headers,
        previous_pph="yes",
        chronic_kidney_disease="no",
        previous_birth_date=previous_birth.isoformat(),
        height_cm="158.5",
        pre_pregnancy_weight_kg="52.0",
        pre_pregnancy_weight_source="self_reported",
    )
    assert response.status_code == 201, response.content
    pregnancy = response.json()["current_pregnancy"]
    assert pregnancy["previous_pph"] == "yes" and pregnancy["chronic_kidney_disease"] == "no"
    assert pregnancy["previous_stillbirth"] == "unknown" and pregnancy["autoimmune_disease"] == "unknown"
    flags = pregnancy["risk_factors"]
    assert flags["present"] == ["previous_pph"]
    assert "chronic_kidney_disease" not in flags["present"] + flags["unanswered"]  # "no" is neither
    assert "autoimmune_disease" in flags["unanswered"]
    assert flags["derived"] == ["short_interpregnancy_interval"]
    assert flags["interpregnancy_interval"]["months"] == 12 and flags["interpregnancy_interval"]["short"] is True
    assert flags["affects_risk_score"] is False and "WHO" in flags["sources"]["short_interpregnancy_interval"]
    assert pregnancy["pre_pregnancy_bmi"] == 20.7  # 52 / 1.585^2


def test_the_interval_is_unknown_without_a_date_never_no(client, staff):
    _h, headers, _o = staff
    pregnancy = onboard(client, headers).json()["current_pregnancy"]
    assert pregnancy["risk_factors"]["interpregnancy_interval"]["short"] is None
    assert pregnancy["risk_factors"]["derived"] == []
    assert pregnancy["pre_pregnancy_bmi"] is None


def test_interval_arithmetic_at_the_24_month_line():
    start = date(2026, 6, 15)
    assert whole_months_between(date(2024, 6, 15), start) == 24
    assert whole_months_between(date(2024, 6, 16), start) == 23
    p = Pregnancy(lmp=start, previous_birth_date=date(2024, 6, 15))
    assert interpregnancy_interval(p)["short"] is False
    p.previous_birth_date = date(2024, 6, 16)
    assert interpregnancy_interval(p)["short"] is True


@pytest.mark.parametrize(
    ("fields", "error_field"),
    [
        ({"previous_birth_date": (LMP + timedelta(days=10)).isoformat()}, "previous_birth_date"),
        ({"previous_birth_date": (date.today() + timedelta(days=3)).isoformat()}, "previous_birth_date"),
        ({"pre_pregnancy_weight_kg": "55"}, "pre_pregnancy_weight_source"),
        ({"height_cm": "90"}, "height_cm"),
        ({"pre_pregnancy_weight_kg": "250", "pre_pregnancy_weight_source": "measured"}, "pre_pregnancy_weight_kg"),
        ({"previous_pph": "maybe"}, "previous_pph"),
    ],
)
def test_bad_history_is_refused(client, staff, fields, error_field):
    _h, headers, _o = staff
    response = onboard(client, headers, **fields)
    assert response.status_code == 400, response.content
    assert error_field in json.dumps(response.json())


def test_the_patient_list_counts_her_flags(client, staff):
    _h, headers, _o = staff
    onboard(
        client,
        headers,
        previous_c_section="yes",
        autoimmune_disease="yes",
        previous_birth_date=(LMP - timedelta(days=200)).isoformat(),
    )
    row = client.get(PATIENTS, **headers).json()["results"][0]
    assert row["risk_factor_count"] == 3  # two answered yes + the short interval


def test_prefill_suggests_from_her_earlier_pregnancies_and_saves_nothing(client, staff):
    _h, headers, other = staff
    created = onboard(client, headers, previous_c_section="yes", chronic_hypertension="yes").json()
    patient_id = created["id"]
    pregnancy = Pregnancy.objects.get(pk=created["current_pregnancy"]["id"])
    # It ended early: delivered at 34 weeks.
    assert pregnancy.edd is not None
    outcome = pregnancy.edd - timedelta(weeks=6)
    pregnancy.status = Pregnancy.STATUS_DELIVERED
    pregnancy.outcome_date = outcome
    pregnancy.save()

    url = f"/api/patients/{patient_id}/pregnancies/prefill/"
    response = client.get(url, **headers)
    assert response.status_code == 200, response.content
    body = response.json()
    suggestions = body["suggestions"]
    assert suggestions["previous_c_section"]["value"] == "yes"
    assert suggestions["chronic_hypertension"]["value"] == "yes"
    assert suggestions["previous_preterm_birth"]["value"] == "yes"
    assert suggestions["previous_birth_date"]["value"] == outcome.isoformat()
    assert "multiple_pregnancy" not in suggestions  # about one pregnancy only
    assert [row["pregnancy_id"] for row in body["based_on"]] == [str(pregnancy.pk)]
    # Nothing saved; another hospital gets 404.
    assert Pregnancy.objects.filter(patient_id=patient_id).count() == 1
    assert client.get(url, **other).status_code == 404


def test_history_never_changes_the_risk_score(client, make_hospital, make_staff, auth):
    """The same reading, one pregnancy with every new history flag "yes" and
    one without: the same assessment (X3, the engine does not read them)."""
    hospital = make_hospital("Engine Hospital")
    headers = auth(hospital.admin.email)
    provider = make_staff(hospital.org, settings.ROLE_PROVIDER, "doc@engine.test")
    provider_headers = auth(provider.email)
    plain = onboard(client, headers).json()["current_pregnancy"]["id"]
    flagged = onboard(
        client,
        headers,
        previous_pph="yes",
        previous_stillbirth="yes",
        chronic_kidney_disease="yes",
        autoimmune_disease="yes",
        previous_birth_date=(LMP - timedelta(days=100)).isoformat(),
    ).json()["current_pregnancy"]["id"]

    def reading(pregnancy_id):
        return client.post(
            f"/api/pregnancies/{pregnancy_id}/readings/",
            data={"source": "manual", "systolic_bp": 132, "diastolic_bp": 84, "heart_rate": 92},
            content_type="application/json",
            **provider_headers,
        ).json()

    a, b = reading(plain), reading(flagged)
    assert (a["risk_level"], a["final_source"], a["safety_net_level"]) == (
        b["risk_level"],
        b["final_source"],
        b["safety_net_level"],
    )


def test_review_batch41_a_miscarriage_is_never_suggested_as_her_last_birth(client, staff):
    _h, headers, _o = staff
    created = onboard(client, headers).json()
    pregnancy = Pregnancy.objects.get(pk=created["current_pregnancy"]["id"])
    assert pregnancy.edd is not None
    pregnancy.status = Pregnancy.STATUS_MISCARRIAGE
    pregnancy.outcome_date = pregnancy.edd - timedelta(weeks=28)
    pregnancy.save()

    body = client.get(f"/api/patients/{created['id']}/pregnancies/prefill/", **headers).json()
    assert "previous_birth_date" not in body["suggestions"]
