"""Fixes from the 12 Dec 2026 review of the hospital's clinical endpoints."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.alerts import services as alert_services
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

pytestmark = pytest.mark.django_db

HIGH_BP = {"source": "manual", "systolic_bp": 165, "diastolic_bp": 112}


def post(client, url, body, headers):
    return client.post(url, data=json.dumps(body), content_type="application/json", **headers)


def live(pregnancy):
    return Alert.objects.filter(pregnancy=pregnancy, status__in=Alert.LIVE_STATUSES).first()


def test_rescoring_a_reading_already_resolved_raises_no_new_alert(client, world):
    """POST .../risk/ re-scores her latest reading. After a clinician resolved
    its alert, that wrote a new High alert (watch) and could email her family."""
    readings = f"/api/pregnancies/{world.pregnancy.pk}/readings/"
    assert post(client, readings, HIGH_BP, world.provider_auth).status_code == 201
    alert = live(world.pregnancy)
    assert post(client, f"/api/alerts/{alert.pk}/resolve/", {}, world.provider_auth).status_code == 200

    response = post(client, f"/api/pregnancies/{world.pregnancy.pk}/risk/", {}, world.admin_auth)

    assert response.status_code == 201, response.content
    assert live(world.pregnancy) is None
    # A NEW reading with the same breach during the watch still raises High.
    assert post(client, readings, HIGH_BP, world.provider_auth).status_code == 201
    assert live(world.pregnancy).level == "high"


def test_two_acknowledgements_record_one(world):
    VitalReading.objects.create(
        pregnancy=Pregnancy.objects.get(pk=world.pregnancy.pk),
        source="manual",
        systolic_bp=165,
        diastolic_bp=112,
        recorded_at=timezone.now(),
    )
    stale = live(world.pregnancy)
    other = Alert.objects.get(pk=stale.pk)
    alert_services.acknowledge_alert(other, world.nurse)
    alert_services.acknowledge_alert(stale, world.provider)  # its copy still says "open"

    stale.refresh_from_db()
    assert stale.acknowledged_by == world.nurse
    assert stale.events.filter(kind=AlertEvent.KIND_ACKNOWLEDGED).count() == 1


def test_resolving_a_copy_whose_level_changed_leaves_it_live(world):
    VitalReading.objects.create(
        pregnancy=Pregnancy.objects.get(pk=world.pregnancy.pk),
        source="manual",
        systolic_bp=165,
        diastolic_bp=112,
        recorded_at=timezone.now(),
    )
    stale = live(world.pregnancy)
    Alert.objects.filter(pk=stale.pk).update(level="medium" if stale.level == "high" else "high")

    alert_services.resolve_alert(stale, world.provider)

    assert live(world.pregnancy) is not None


def test_a_nurse_cannot_deactivate_a_patient_by_patch(client, world):
    response = client.patch(
        f"/api/patients/{world.patient.pk}/",
        data=json.dumps({"is_active": False}),
        content_type="application/json",
        **world.nurse_auth,
    )
    assert response.status_code in (200, 400)
    world.patient.refresh_from_db()
    assert world.patient.is_active is True


def test_deactivate_refuses_a_reason_that_is_not_text(client, world):
    url = f"/api/patients/{world.patient.pk}/deactivate/"
    assert post(client, url, {"reason": 5}, world.admin_auth).status_code == 400
    assert post(client, url, {"reason": "x" * 1001}, world.admin_auth).status_code == 400
    world.patient.refresh_from_db()
    assert world.patient.is_active is True
    # null is read as no reason (it was a NOT NULL error answered as a misleading 409).
    assert post(client, url, {"reason": None}, world.admin_auth).status_code == 200


def test_a_reading_from_before_the_pregnancy_is_refused(client, world):
    readings = f"/api/pregnancies/{world.pregnancy.pk}/readings/"
    old = (timezone.now() - timedelta(days=3650)).isoformat()
    response = post(
        client, readings, {"source": "manual", "hemoglobin": "7.0", "recorded_at": old}, world.provider_auth
    )
    assert response.status_code == 400, response.content
    assert not VitalReading.objects.filter(pregnancy=world.pregnancy, hemoglobin=7).exists()


@pytest.mark.parametrize("level", [[], {}, 5], ids=["list", "dict", "number"])
def test_review_refuses_a_level_that_is_not_text(client, world, level):
    post(client, f"/api/pregnancies/{world.pregnancy.pk}/readings/", HIGH_BP, world.provider_auth)
    assessment = RiskAssessment.objects.filter(pregnancy=world.pregnancy).latest("assessed_at")
    url = f"/api/pregnancies/{world.pregnancy.pk}/risk/{assessment.pk}/review/"
    assert post(client, url, {"confirmed_risk_level": level}, world.provider_auth).status_code == 400
    bulk = {
        "items": [{"assessment_id": str(assessment.pk), "review_status": "reviewed", "confirmed_risk_level": level}]
    }
    assert post(client, "/api/risk/bulk-review/", bulk, world.provider_auth).status_code == 400


def test_a_secondary_provider_of_another_hospital_is_refused(client, world):
    """Only RLS stopped this in production; locally the patient pointed at the
    other hospital's clinician and the detail echoed them back."""
    from momcare_platform.core.staff.models import SecondaryProvider  # noqa: PLC0415

    theirs = SecondaryProvider.objects.create(organization=world.b.org, name="Far Doctor")
    response = client.patch(
        f"/api/patients/{world.patient.pk}/",
        data=json.dumps({"secondary_provider": str(theirs.pk)}),
        content_type="application/json",
        **world.admin_auth,
    )
    assert response.status_code == 400, response.content
    world.patient.refresh_from_db()
    assert world.patient.secondary_provider_id is None


def test_first_visit_labs_from_before_the_pregnancy_are_refused(client, world):
    """Her first Hb is carried forward until the next test: a mistyped year
    became her standing value."""
    from momcare_platform.conftest import with_onboarding_defaults  # noqa: PLC0415
    from momcare_platform.core.ngo.tests.fixtures import punjab  # noqa: PLC0415

    lmp = timezone.localdate() - timedelta(weeks=12)
    body = with_onboarding_defaults(
        {
            "first_name": "Rabia",
            "address_line1": "House 12, Street 4",
            "address_line2": "F-7",
            "city": "Lahore",
            "postal_code": "54000",
            "country_code": "PK",
            "admin1": punjab().pk,
            "pregnancy": {"lmp": lmp.isoformat()},
            "first_visit_labs": {
                "hemoglobin": "7.0",
                "blood_glucose": "88",
                "glucose_context": "fasting",
                "measured_at": (timezone.now() - timedelta(days=3650)).isoformat(),
            },
        }
    )
    response = post(client, "/api/patients/", body, world.admin_auth)
    assert response.status_code == 400, response.content
    assert "first_visit_labs" in response.json()
