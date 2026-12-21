"""Feature switches reach every switchable feature (Phase 16, design X6/A2).

For each switchable key: the hospital's endpoints answer normally while it is
on, 403 ``feature_disabled`` once the platform admin switches it off at that
hospital, and another hospital is untouched. The background paths check the
same switch (no AI call for a switched-off AI feature)."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.organization import features
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db


def switch_off(org, key: str) -> None:
    ModuleRegistry.objects.update_or_create(
        organization=org, module_key=key, defaults={"display_name": key, "is_active": False, "reason": "test"}
    )


# (key, who, path) -- a representative endpoint of each switchable feature,
# for hospital staff and (where she has one) her app.
GATED = [
    ("nutrition", "mother_auth", "/api/my-nutrition/entries/"),
    ("nutrition", "mother_auth", "/api/my-nutrition/water/"),
    ("nutrition", "provider_auth", "/api/pregnancies/{pregnancy}/nutrition-log/"),
    ("meal_photo_ai", "mother_auth", "/api/my-nutrition/photos/{random}/"),
    ("lab_documents", "mother_auth", "/api/my-documents/"),
    ("lab_documents", "provider_auth", "/api/lab-reviews/"),
    ("ai_summary", "provider_auth", "/api/patients/{patient}/ai-summary/"),
    ("appointments", "admin_auth", "/api/appointments/"),
    ("appointments", "mother_auth", "/api/my-appointments/"),
    ("population_insight", "provider_auth", "/api/reports/population-insight/"),
    ("report_exports", "admin_auth", "/api/reports/exports/"),
    ("ngo_band_applications", "admin_auth", "/api/band-applications/"),
    ("ngo_band_applications", "mother_auth", "/api/my-band-applications/"),
    ("antenatal_visits", "provider_auth", "/api/pregnancies/{pregnancy}/visits/"),
    ("antenatal_visits", "nurse_auth", "/api/pregnancies/{pregnancy}/weight-gain/"),
    ("antenatal_visits", "mother_auth", "/api/my-visits/"),
    # Phase 17: the WHO schedule rides on antenatal_visits; reminders and
    # tasks/handovers have their own keys.
    ("antenatal_visits", "nurse_auth", "/api/pregnancies/{pregnancy}/anc-schedule/"),
    ("antenatal_visits", "mother_auth", "/api/my-anc-schedule/"),
    ("clinical_reminders", "provider_auth", "/api/pregnancies/{pregnancy}/reminders/"),
    ("clinical_tasks", "nurse_auth", "/api/tasks/"),
    ("clinical_tasks", "provider_auth", "/api/handovers/"),
    # Phase 18: screening (clinicians, and hers) and printouts.
    ("mental_health_screening", "provider_auth", "/api/pregnancies/{pregnancy}/mental-health-screenings/"),
    ("mental_health_screening", "mother_auth", "/api/my-mental-health-screenings/"),
    ("printouts", "nurse_auth", "/api/printouts/{random}/"),
    ("printouts", "mother_auth", "/api/my-printouts/"),
    # Phase 19: her app's companions, family access and teleconsult.
    ("fetal_movements", "mother_auth", "/api/my-fetal-movements/"),
    ("fetal_movements", "nurse_auth", "/api/pregnancies/{pregnancy}/fetal-movements/"),
    ("contraction_timer", "mother_auth", "/api/my-contractions/"),
    ("contraction_timer", "provider_auth", "/api/pregnancies/{pregnancy}/contraction-sessions/"),
    ("birth_plan", "mother_auth", "/api/my-birth-plan/"),
    ("birth_plan", "nurse_auth", "/api/pregnancies/{pregnancy}/birth-plan/"),
    # family_access: her own list of grants and their revoke stay open while the
    # feature is off (review batch 44: she must be able to END access); her
    # invitation stays gated (an empty body is a 400 while it is on).
    ("family_access", "mother_auth", "POST /api/my-family-access/"),
    ("teleconsult", "provider_auth", "/api/appointments/{random}/join/"),
    ("teleconsult", "mother_auth", "/api/my-appointments/{random}/join/"),
    # Phase 20: her weekly content.
    ("weekly_content", "mother_auth", "/api/my-weekly-content/"),
    # Phase 21: the hospital's inbox of NGOs' community referrals.
    ("community_referrals", "admin_auth", "/api/community-referrals/"),
    # Phase 23: bulk onboarding by CSV (hospital administrators).
    ("bulk_import", "admin_auth", "/api/bulk-imports/"),
    # Her AI assistant (21 Dec 2026): asking is gated (an empty body is a 400
    # while it is on); her status GET stays open so the app can say why.
    ("ai_assistant", "mother_auth", "POST /api/my-assistant/ask/"),
    # Care messaging (21 Dec 2026): her conversation and the staff inbox.
    ("care_messages", "mother_auth", "/api/my-messages/"),
    ("care_messages", "provider_auth", "/api/care-messages/inbox/"),
    ("care_messages", "admin_auth", "/api/patients/{patient}/messages/"),
]


def test_every_switchable_view_key_has_a_gate_test():
    covered = {key for key, _who, _path in GATED} | {"ai_care_plans"}  # tested below (no view)
    assert covered == set(features.SWITCHABLE_KEYS)


@pytest.mark.parametrize(("key", "who", "path"), GATED)
def test_switching_a_feature_off_answers_403_at_that_hospital_only(client, clinic, key, who, path):
    method, _, path = path.rpartition(" ")
    url = path.format(pregnancy=clinic.pregnancy.pk, patient=clinic.patient.pk, random=uuid.uuid4())
    headers = getattr(clinic, who)

    def call():
        if method == "POST":
            return client.post(url, data={}, content_type="application/json", **headers)
        return client.get(url, **headers)

    before = call()
    assert before.status_code != 403, before.content

    switch_off(clinic.a.org, key)

    after = call()
    assert after.status_code == 403
    assert after.json()["code"] == "feature_disabled" and after.json()["feature"] == key
    # Hospital B is untouched (its own staff, its own switch rows).
    if who in ("provider_auth", "nurse_auth", "admin_auth"):
        other_url = path.format(
            pregnancy=clinic.other_patient.current_pregnancy.pk, patient=clinic.other_patient.pk, random=uuid.uuid4()
        )
        other = client.get(other_url, **(clinic.other_provider_auth if who != "admin_auth" else clinic.other_auth))
        assert other.status_code != 403, other.content


def test_a_feature_needs_the_features_it_depends_on(client, clinic):
    url = f"/api/my-nutrition/photos/{uuid.uuid4()}/"
    assert client.get(url, **clinic.mother_auth).status_code == 404
    switch_off(clinic.a.org, "nutrition")  # meal photos depend on the food log
    assert client.get(url, **clinic.mother_auth).json()["feature"] == "meal_photo_ai"


def test_her_home_and_me_carry_the_features_map(client, clinic):
    switch_off(clinic.a.org, "appointments")
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert home["features"]["appointments"] is False and home["features"]["readings"] is True
    assert home["today"]["appointments_today"] == [] and home["today"]["next_appointment"] is None
    me = client.get("/api/auth/me/", **clinic.mother_auth).json()
    assert me["features"]["appointments"] is False and me["features"]["nutrition"] is True
    staff = client.get("/api/organization/me/features/", **clinic.provider_auth).json()
    assert staff["enabled"]["appointments"] is False
    # The login response the live portal parses is unchanged (no features key).
    login = client.post(
        "/api/auth/login/",
        data={"email": clinic.provider.email, "password": DEFAULT_PASSWORD},
        content_type="application/json",
    ).json()
    assert "features" not in login["user"]


def test_ai_summary_switched_off_makes_no_ai_call(clinic):
    from momcare_platform.core.ai.services import generate_patient_summary  # noqa: PLC0415

    switch_off(clinic.a.org, "ai_summary")
    with patch("momcare_platform.core.ai.openrouter_client.generate") as call:
        assert generate_patient_summary(clinic.patient) is False
    call.assert_not_called()


def test_ai_care_plans_switched_off_keeps_the_plan_without_an_ai_call(client, clinic):
    from momcare_platform.modules.pregnancy.care_plans.models import CarePlanSectionVersion  # noqa: PLC0415

    switch_off(clinic.a.org, "ai_care_plans")
    with patch("momcare_platform.core.ai.openrouter_client.generate_researched") as researched:
        response = client.post(
            f"/api/pregnancies/{clinic.pregnancy.pk}/readings/",
            data={"source": "manual", "systolic_bp": 120, "diastolic_bp": 78},
            content_type="application/json",
            **clinic.provider_auth,
        )
    assert response.status_code == 201
    researched.assert_not_called()
    versions = CarePlanSectionVersion.objects.filter(care_plan__pregnancy=clinic.pregnancy)
    # The plan still exists, on its safe generic baseline (medicines and notes keep their home).
    assert versions.exists() and all(v.is_fallback for v in versions)


def test_ai_care_plans_on_still_calls_the_ai(client, clinic):
    with patch("momcare_platform.core.ai.openrouter_client.generate_researched", return_value=None) as researched:
        client.post(
            f"/api/pregnancies/{clinic.pregnancy.pk}/readings/",
            data={"source": "manual", "systolic_bp": 120, "diastolic_bp": 78},
            content_type="application/json",
            **clinic.provider_auth,
        )
    assert researched.called


def test_a_switched_off_feature_cannot_be_read_by_a_patient_before_enrolment_either_way(client, db):
    """No hospital, nothing to switch: a woman before enrolment is judged by
    the view's own rules (here: enrolment required), never by a switch."""
    user = User.objects.create_user(
        email="early@app.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    token = client.post(
        "/api/auth/login/",
        data={"email": user.email, "password": DEFAULT_PASSWORD},
        content_type="application/json",
    ).json()["access"]
    response = client.get("/api/my-visits/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert response.status_code == 403 and response.json()["code"] == "enrolment_required"
