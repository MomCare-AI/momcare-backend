"""The structured antenatal visit (Phase 16, design C2): one reading path,
permissions, tenancy, validation, the 24-hour correction window, display
flags, her own list and the data export."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

pytestmark = pytest.mark.django_db


def visits_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/visits/"


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def patch(client, url, headers, body):
    return client.patch(url, data=body, content_type="application/json", **headers)


BP_VISIT = {
    "weight_kg": "64.5",
    "fundal_height_cm": "20",
    "fetal_heart_rate_bpm": 140,
    "fetal_movements": "felt",
    "oedema": "none",
    "urine_protein": "negative",
    "urine_glucose": "negative",
    "notes": "Feeling well. Reviewed iron tablets.",
    "vitals": {"systolic_bp": 118, "diastolic_bp": 76, "heart_rate": 82},
}


# ── One reading path ─────────────────────────────────────────────────────────


def test_a_visit_bp_makes_exactly_one_reading_and_one_assessment(client, clinic):
    readings_before = VitalReading.objects.filter(pregnancy=clinic.pregnancy).count()
    assessments_before = RiskAssessment.objects.filter(pregnancy=clinic.pregnancy).count()

    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, BP_VISIT)

    assert response.status_code == 201, response.content
    body = response.json()
    readings = VitalReading.objects.filter(pregnancy=clinic.pregnancy)
    assert readings.count() == readings_before + 1
    assert RiskAssessment.objects.filter(pregnancy=clinic.pregnancy).count() == assessments_before + 1
    reading = readings.order_by("-created_at").first()
    assert reading is not None
    # Exactly the staff manual path: source manual, by the clinician, scored.
    assert reading.source == VitalReading.SOURCE_MANUAL
    assert reading.recorded_by_id == clinic.provider.pk
    assert reading.systolic_bp == 118 and reading.diastolic_bp == 76 and reading.heart_rate == 82
    assert RiskAssessment.objects.filter(reading=reading).count() == 1
    visit = ClinicalVisit.objects.get(pk=body["id"])
    assert visit.reading_id == reading.pk
    assert visit.organization_id == clinic.a.org.pk and visit.location_id == clinic.location.pk
    # The visit response embeds the reading endpoint's own risk block.
    assert body["reading"]["id"] == str(reading.pk)
    for key in ("risk_changed", "risk_level", "level_changed", "final_source", "safety_net_level"):
        assert key in body["reading"]
    assert body["reading"]["final_source"] in ("model", "safety_net", "both")
    # The visit's own measurements, and a default WHO contact (20 weeks -> 2).
    assert body["weight_kg"] == "64.5" and body["fetal_heart_rate_bpm"] == 140
    assert body["contact_number"] == 2
    assert body["gestational_age"]["weeks"] == 20
    assert body["recorded_by"]["id"] == str(clinic.provider.pk)


def test_a_visit_without_vitals_writes_no_reading(client, clinic):
    before = VitalReading.objects.count()
    response = post(client, visits_url(clinic.pregnancy), clinic.nurse_auth, {"weight_kg": "63"})
    assert response.status_code == 201, response.content
    assert response.json()["reading"] is None and response.json()["reading_id"] is None
    assert VitalReading.objects.count() == before


def test_a_high_visit_bp_is_scored_and_alerted_like_any_manual_reading(client, clinic):
    response = post(
        client,
        visits_url(clinic.pregnancy),
        clinic.provider_auth,
        {"vitals": {"systolic_bp": 172, "diastolic_bp": 112}},
    )
    assert response.status_code == 201, response.content
    assert response.json()["reading"]["risk_level"] == "high"
    from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415

    assert Alert.objects.filter(pregnancy=clinic.pregnancy, source="vitals").exists()


def test_invalid_vitals_save_nothing(client, clinic):
    readings, visits = VitalReading.objects.count(), ClinicalVisit.objects.count()
    response = post(
        client,
        visits_url(clinic.pregnancy),
        clinic.provider_auth,
        {"weight_kg": "60", "vitals": {"systolic_bp": 120}},
    )
    assert response.status_code == 400
    assert "vitals" in response.json()
    assert (VitalReading.objects.count(), ClinicalVisit.objects.count()) == (readings, visits)


# ── Who may, and tenancy ─────────────────────────────────────────────────────


def test_clinicians_write_staff_read_others_refused(client, clinic, make_staff):
    url = visits_url(clinic.pregnancy)
    care_manager = make_staff(clinic.a.org, "care_manager", "cm@clinic.test")
    from momcare_platform.conftest import DEFAULT_PASSWORD  # noqa: PLC0415

    cm_login = client.post(
        "/api/auth/login/",
        data={"email": care_manager.email, "password": DEFAULT_PASSWORD},
        content_type="application/json",
    ).json()["access"]
    assert post(client, url, clinic.nurse_auth, {"weight_kg": "61"}).status_code == 201
    assert post(client, url, {"HTTP_AUTHORIZATION": f"Bearer {cm_login}"}, {"weight_kg": "61"}).status_code == 201
    # The hospital admin oversees; a visit is a clinical record.
    assert post(client, url, clinic.admin_auth, {"weight_kg": "61"}).status_code == 403
    assert client.get(url, **clinic.admin_auth).status_code == 200
    # Her app never writes one, nor reads the staff list.
    assert post(client, url, clinic.mother_auth, {"weight_kg": "61"}).status_code == 403
    assert client.get(url, **clinic.mother_auth).status_code == 403


def test_another_hospital_gets_404_never_403(client, clinic):
    visit = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"weight_kg": "61"}).json()
    assert client.get(visits_url(clinic.pregnancy), **clinic.other_provider_auth).status_code == 404
    assert (
        post(client, visits_url(clinic.pregnancy), clinic.other_provider_auth, {"weight_kg": "61"}).status_code == 404
    )
    assert client.get(f"/api/visits/{visit['id']}/", **clinic.other_provider_auth).status_code == 404
    assert patch(client, f"/api/visits/{visit['id']}/", clinic.other_provider_auth, {"notes": "x"}).status_code == 404
    assert client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/weight-gain/", **clinic.other_auth).status_code == 404


# ── Validation ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"weight_kg": "250"}, "weight_kg"),
        ({"fundal_height_cm": "3"}, "fundal_height_cm"),
        ({"fetal_heart_rate_bpm": 300}, "fetal_heart_rate_bpm"),
        ({"fetal_heart_rate_bpm": 140, "fetal_heart_not_heard": True}, "fetal_heart_not_heard"),
        ({"urine_protein": "5+"}, "urine_protein"),
        ({"contact_number": 9}, "contact_number"),
        ({"weight": "60"}, "weight"),
        ({"vitals": {"stress_score": 3}}, "vitals"),
        ({"checklist": {"ifa_given": True}}, "checklist"),
        ({"presentation": "breech"}, "presentation"),
        ({"visited_at": "2099-01-01T10:00:00Z"}, "visited_at"),
    ],
)
def test_bad_input_is_refused_with_the_field_named(client, clinic, body, field):
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, body)
    assert response.status_code == 400, response.content
    assert field in response.json()


def test_a_visit_before_this_pregnancy_began_is_refused(client, clinic):
    before = (timezone.now() - timedelta(weeks=30)).isoformat()
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"visited_at": before})
    assert response.status_code == 400 and response.json()["code"] == "before_pregnancy"


def test_presentation_is_accepted_from_36_weeks(client, clinic):
    clinic.pregnancy.lmp = timezone.localdate() - timedelta(weeks=37)
    clinic.pregnancy.edd = None
    clinic.pregnancy.save()
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"presentation": "cephalic"})
    assert response.status_code == 201, response.content
    assert response.json()["contact_number"] == 7


def test_only_an_active_pregnancy_takes_a_visit(client, clinic):
    clinic.pregnancy.status = "delivered"
    clinic.pregnancy.outcome_date = timezone.localdate()
    clinic.pregnancy.save()
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"weight_kg": "60"})
    assert response.status_code == 400 and response.json()["code"] == "pregnancy_not_active"


# ── Appointment completion ───────────────────────────────────────────────────


def _appointment(clinic, patient=None, *, start=None):
    patient = patient or clinic.patient
    start = start or timezone.now() - timedelta(minutes=10)
    slot = AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=clinic.provider.staff,
        starts_at=start,
        ends_at=start + timedelta(minutes=30),
        created_by=clinic.a.admin,
    )
    return Appointment.objects.create(
        organization=clinic.a.org,
        patient=patient,
        pregnancy=patient.current_pregnancy,
        slot=slot,
        location=clinic.location,
        staff=clinic.provider.staff,
        appointment_type="anc_visit",
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
        booked_by=clinic.a.admin,
    )


def test_a_visit_completes_her_booked_appointment(client, clinic):
    appointment = _appointment(clinic)
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"appointment": str(appointment.pk)})
    assert response.status_code == 201, response.content
    appointment.refresh_from_db()
    assert appointment.status == Appointment.STATUS_COMPLETED
    assert appointment.completed_by_id == clinic.provider.pk
    assert response.json()["appointment_id"] == str(appointment.pk)


def test_another_womans_appointment_cannot_be_linked(client, clinic):
    theirs = _appointment(clinic, clinic.neighbour)
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"appointment": str(theirs.pk)})
    assert response.status_code == 400
    theirs.refresh_from_db()
    assert theirs.status == Appointment.STATUS_BOOKED


def test_a_future_appointment_cannot_be_completed_by_a_visit(client, clinic):
    later = _appointment(clinic, start=timezone.now() + timedelta(days=2))
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"appointment": str(later.pk)})
    assert response.status_code == 400 and response.json()["code"] == "appointment_not_completable"
    assert not ClinicalVisit.objects.filter(appointment=later).exists()


# ── Correcting within 24 hours ───────────────────────────────────────────────


def test_a_clinician_corrects_a_visit_within_24_hours_only(client, clinic):
    visit = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, BP_VISIT).json()
    url = f"/api/visits/{visit['id']}/"

    response = patch(client, url, clinic.nurse_auth, {"weight_kg": "65.0", "notes": "Weighed again."})
    assert response.status_code == 200, response.content
    assert response.json()["weight_kg"] == "65.0" and response.json()["updated_by"]["id"] == str(clinic.nurse.pk)

    # Never the reading (a wrong reading is corrected by a new one), the date or the appointment.
    for locked in ({"vitals": {"systolic_bp": 130, "diastolic_bp": 80}}, {"visited_at": timezone.now().isoformat()}):
        assert patch(client, url, clinic.provider_auth, locked).status_code == 400
    assert patch(client, url, clinic.admin_auth, {"notes": "x"}).status_code == 403

    with bypass_rls():
        ClinicalVisit.objects.filter(pk=visit["id"]).update(created_at=timezone.now() - timedelta(hours=25))
    late = patch(client, url, clinic.provider_auth, {"notes": "Too late."})
    assert late.status_code == 409 and late.json()["code"] == "visit_locked"
    assert client.get(url, **clinic.provider_auth).json()["is_editable"] is False


# ── Display flags (never alerts) ─────────────────────────────────────────────


def test_flags_fhr_outside_110_160_and_proteinuria_with_raised_bp(client, clinic):
    body = {
        "fetal_heart_rate_bpm": 172,
        "urine_protein": "2+",
        "vitals": {"systolic_bp": 148, "diastolic_bp": 96},
    }
    visit = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, body).json()
    codes = {flag["code"] for flag in visit["flags"]}
    assert codes == {"fetal_heart_rate_outside_110_160", "proteinuria_with_raised_bp"}
    assert all(flag["source"] for flag in visit["flags"])

    calm = post(
        client,
        visits_url(clinic.pregnancy),
        clinic.provider_auth,
        {"fetal_heart_rate_bpm": 135, "urine_protein": "1+", "vitals": {"systolic_bp": 118, "diastolic_bp": 74}},
    ).json()
    assert calm["flags"] == []
    trace = post(
        client,
        visits_url(clinic.pregnancy),
        clinic.provider_auth,
        {"urine_protein": "trace", "vitals": {"systolic_bp": 150, "diastolic_bp": 95}},
    ).json()
    assert trace["flags"] == []


# ── Reading back ─────────────────────────────────────────────────────────────


def test_list_kind_filter_detail_and_a_fixed_query_count(client, clinic):
    url = visits_url(clinic.pregnancy)
    post(client, url, clinic.provider_auth, BP_VISIT)

    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(url, **clinic.provider_auth).status_code == 200
        return len(ctx.captured_queries)

    count()  # warm the per-hospital feature cache
    one = count()
    for _ in range(4):
        post(client, url, clinic.provider_auth, BP_VISIT)
    assert count() == one

    listing = client.get(url, **clinic.provider_auth).json()
    assert listing["count"] == 5
    assert client.get(f"{url}?kind=anc", **clinic.provider_auth).json()["count"] == 5
    assert client.get(f"{url}?kind=nope", **clinic.provider_auth).status_code == 400
    detail = client.get(f"/api/visits/{listing['results'][0]['id']}/", **clinic.provider_auth).json()
    assert detail["reading"]["systolic_bp"] is not None


def test_her_visits_show_when_where_weight_and_bp_never_the_notes(client, clinic):
    post(client, visits_url(clinic.pregnancy), clinic.provider_auth, BP_VISIT)
    mine = client.get("/api/my-visits/", **clinic.mother_auth)
    assert mine.status_code == 200
    row = mine.json()["results"][0]
    assert row["blood_pressure"] == {"systolic": 118, "diastolic": 76}
    assert row["weight_kg"] == "64.5" and row["place"] == clinic.location.name
    for hidden in ("notes", "flags", "urine_protein", "fetal_heart_rate_bpm", "recorded_by", "reading"):
        assert hidden not in row
    # Another woman at the same hospital sees none of hers.
    assert client.get("/api/my-visits/", **clinic.neighbour_auth).json()["count"] == 0


def test_her_visits_need_her_enrolment(client, clinic):
    clinic.patient.user.organization = None
    clinic.patient.user.save(update_fields=["organization"])
    from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD  # noqa: PLC0415

    token = client.post(
        "/api/auth/login/",
        data={"email": clinic.patient.user.email, "password": MOTHER_PASSWORD},
        content_type="application/json",
    ).json()["access"]
    response = client.get("/api/my-visits/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert response.status_code == 403 and response.json()["code"] == "enrolment_required"


def test_her_data_export_lists_her_visits_without_notes(clinic, client):
    post(client, visits_url(clinic.pregnancy), clinic.provider_auth, BP_VISIT)
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    with bypass_rls():
        sections: dict[str, Any] = dict(build_sections(clinic.patient.user))
    visits = sections["antenatal_visits"]
    assert len(visits) == 1 and visits[0]["weight_kg"] == "64.5"
    assert "notes" not in visits[0]
    assert "previous_pph" in sections["pregnancies"][0] and "height_cm" in sections["pregnancies"][0]


def test_the_weight_gain_chart_uses_the_visits_weights(client, clinic):
    pregnancy = clinic.pregnancy
    pregnancy.height_cm = Decimal("160.0")
    pregnancy.pre_pregnancy_weight_kg = Decimal("56.0")  # BMI 21.9: normal
    pregnancy.pre_pregnancy_weight_source = "self_reported"
    pregnancy.save()
    post(client, visits_url(pregnancy), clinic.provider_auth, {"weight_kg": "60.0"})  # +4.0 at 20 weeks

    chart = client.get(f"/api/pregnancies/{pregnancy.pk}/weight-gain/", **clinic.nurse_auth).json()
    assert chart["bmi"] == 21.9 and chart["bmi_category"] == "normal"
    assert chart["recommendation"]["total_gain_kg"] == {"min": "11.5", "max": "16"}
    point = chart["points"][0]
    assert point["gain_kg"] == "4.0" and point["gestational_age_weeks"] == 20
    # 20 weeks: 0.5 + 7 x 0.35 = 2.95 -> 3.0 (one decimal) ... 2.0 + 7 x 0.50 = 5.5
    assert (point["expected_min_kg"], point["expected_max_kg"]) == ("3.0", "5.5")
    assert point["status"] == "within"
    assert chart["affects_risk_score"] is False and chart["sources"] and chart["builder_calls"]


def test_every_history_answer_has_a_care_plan_label():
    """The care plan lists her "yes" answers by label; a history field without
    one would be a KeyError on her plan the day a clinician ticks it."""
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.care_plans.api.serializers import _FACTOR_LABELS  # noqa: PLC0415

    assert set(Pregnancy.FACTOR_FIELDS) <= set(_FACTOR_LABELS)


def test_iom_bands_categories_and_twins():
    from momcare_platform.modules.pregnancy.visits import weight_gain  # noqa: PLC0415

    assert [weight_gain.bmi_category(b) for b in (18.4, 18.5, 24.9, 25.0, 29.9, 30.0)] == [
        "underweight",
        "normal",
        "normal",
        "overweight",
        "overweight",
        "obese",
    ]
    normal = weight_gain.SINGLETON["normal"]
    # 0 at conception, 0.5-2 kg at 13+0 weeks, then the weekly rate range.
    assert weight_gain.expected_band(normal, 0) == (Decimal("0.0"), Decimal("0.0"))
    assert weight_gain.expected_band(normal, 13 * 7) == (Decimal("0.5"), Decimal("2.0"))
    assert weight_gain.expected_band(normal, 40 * 7) == (Decimal("10.0"), Decimal("15.5"))  # 9.95 rounds half up
    obese = weight_gain.SINGLETON["obese"]
    assert weight_gain.expected_band(obese, 40 * 7) == (Decimal("5.1"), Decimal("9.3"))
    # Twins: totals only (no weekly band), none at all for underweight.
    assert weight_gain.expected_band(weight_gain.TWINS["normal"], 30 * 7) is None
    assert weight_gain.TWINS["underweight"] is None
    assert weight_gain.classify(Decimal("1"), None) == "unknown"
    assert weight_gain.classify(Decimal("1"), (Decimal("2"), Decimal("3"))) == "below"
    assert weight_gain.classify(Decimal("4"), (Decimal("2"), Decimal("3"))) == "above"


def test_the_chart_says_what_is_missing_and_twins_stay_unknown(client, clinic):
    pregnancy = clinic.pregnancy
    post(client, visits_url(pregnancy), clinic.provider_auth, {"weight_kg": "60.0"})
    missing = client.get(f"/api/pregnancies/{pregnancy.pk}/weight-gain/", **clinic.provider_auth).json()
    assert set(missing["missing"]) == {"height_cm", "pre_pregnancy_weight_kg"}
    assert missing["points"][0]["status"] == "unknown" and missing["bmi"] is None

    pregnancy.height_cm = Decimal("160.0")
    pregnancy.pre_pregnancy_weight_kg = Decimal("56.0")
    pregnancy.pre_pregnancy_weight_source = "measured"
    pregnancy.multiple_pregnancy = "yes"
    pregnancy.save()
    twins = client.get(f"/api/pregnancies/{pregnancy.pk}/weight-gain/", **clinic.provider_auth).json()
    assert twins["basis"] == "twins" and twins["recommendation"]["weekly_rate_kg"] is None
    assert twins["recommendation"]["total_gain_kg"] == {"min": "17", "max": "25"}
    assert twins["points"][0]["status"] == "unknown"


def test_an_author_from_another_hospital_is_never_named(client, clinic):
    """After a transfer the receiving hospital reads visits the sender's staff
    wrote. The author prefetch is filtered to the reader's hospital in the
    query, not left to the users table's RLS alone (local runs bypass it)."""
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"weight_kg": "63"})
    assert response.status_code == 201, response.content
    ClinicalVisit.objects.filter(pk=response.json()["id"]).update(recorded_by=clinic.other_provider)

    listed = client.get(visits_url(clinic.pregnancy), **clinic.provider_auth).json()["results"]
    assert listed[0]["recorded_by"] is None


def test_a_visit_dated_year_one_is_a_400_even_without_dating(client, clinic):
    """Without an LMP or EDD nothing bounded it below: year 1 east of UTC was
    stored as a BC timestamp and the re-read answered 500 (12 Dec 2026)."""
    clinic.pregnancy.lmp = None
    clinic.pregnancy.edd = None
    clinic.pregnancy.save()
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"visited_at": "0001-01-01T01:00:00"})
    assert response.status_code == 400, response.content
    assert "visited_at" in response.json()


def test_a_visit_re_reads_the_episode_before_saving(clinic):
    """The view's copy said active; a discharge had committed meanwhile. The
    status is read again under a lock inside the save, so nothing lands on an
    ended episode."""
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.visits import services  # noqa: PLC0415

    stale = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    Pregnancy.objects.filter(pk=stale.pk).update(status="delivered", outcome_date=timezone.localdate())

    with pytest.raises(services.VisitError):
        services.record_visit(stale, {"kind": "anc"}, vitals=None, by=clinic.provider)

    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    assert not ClinicalVisit.objects.filter(pregnancy_id=stale.pk).exists()
