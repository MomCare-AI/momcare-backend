"""Lab reports from home and their review (Phase 6, D9 use 3).

The rule under test throughout: nothing OCR read becomes part of her record
until a clinician presses Verify -- and Verify then behaves exactly like any
other reading for the risk engine (one assessment, carried forward after).
"""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.fixtures import consent
from momcare_platform.core.media.tests.helpers import report_photo_bytes, upload
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading
from momcare_platform.modules.pregnancy.vitals.services import current_risk

pytestmark = pytest.mark.django_db

MY_DOCS = "/api/my-documents/"
REVIEWS = "/api/lab-reviews/"
RESULTS = "/api/lab-results/"
REPORT_TEXT = """
City Diagnostic Lab
Patient Name: Ayesha Khan
Sample Collected: {collected}
Haemoglobin | 9.4 | g/dL | 11.5 - 15.5
Fasting Blood Sugar | 5.4 | mmol/L | 3.9 - 5.5
Serum Ferritin | 11 | ng/mL | 13 - 150
"""


def collected(days_ago=3):
    return (timezone.now().date() - timedelta(days=days_ago)).strftime("%d/%m/%Y")


@pytest.fixture
def report_text(settings):
    settings.MOMCARE_FAKE_OCR_TEXT = REPORT_TEXT.format(collected=collected())
    return settings.MOMCARE_FAKE_OCR_TEXT


def her_upload(client, w):
    return client.post(MY_DOCS, data={"file": upload(report_photo_bytes(), name="cbc.jpg")}, **w.mother_auth)


def pending_review(client, w):
    consent(w.patient)
    response = her_upload(client, w)
    assert response.status_code == 202, response.content
    return LabReview.objects.get(document_id=response.json()["id"])


def post(client, url, body, headers):
    return client.post(url, data=json.dumps(body), content_type="application/json", **headers)


def _contains_value(data, wanted: float) -> bool:
    """Is the number anywhere in the payload, as a number or its text? Checked
    value by value: a substring test on the whole JSON also matched timestamps
    such as "...:19.412", which failed this test about once in a hundred runs."""
    if isinstance(data, dict):
        return any(_contains_value(v, wanted) for v in data.values())
    if isinstance(data, list):
        return any(_contains_value(v, wanted) for v in data)
    if isinstance(data, bool) or data is None:
        return False
    if isinstance(data, (int, float)):
        return float(data) == wanted
    try:
        return float(str(data).strip()) == wanted
    except ValueError:
        return False


# ── Her upload ────────────────────────────────────────────────────────────────


def test_her_upload_needs_consent_and_opens_a_review_for_the_care_team(client, world, report_text):
    assert her_upload(client, world).status_code == 409  # no document-storage consent yet
    consent(world.patient)
    response = her_upload(client, world)
    assert response.status_code == 202, response.content
    body = response.json()
    assert body["category"] == "lab_report" and body["lab_review"]["status"] == "pending"
    # She is told it is waiting -- never shown the raw OCR numbers.
    assert "fields" not in body and not _contains_value(body, 9.4)

    review = LabReview.objects.get(document_id=body["id"])
    assert review.source == LabReview.SOURCE_PATIENT_APP and review.pregnancy == world.pregnancy
    # Phase 7: per person, to her care team (else the hospital's administrators).
    assert Notification.objects.filter(
        organization=world.a.org,
        notification_type="lab_review_pending",
        related_object_id=review.pk,
        target_kind="lab_review",
    ).exists()
    # Nothing is on her record yet.
    assert not LabResult.objects.exists()
    assert not VitalReading.objects.filter(source=VitalReading.SOURCE_LAB_REPORT).exists()


def test_before_enrolment_she_cannot_send_a_lab_report(client, world, report_text):
    world.pregnancy.status = "delivered"
    world.pregnancy.save(update_fields=["status"])
    response = her_upload(client, world)
    assert response.status_code == 403
    assert response.json()["code"] == "enrolment_required"


def test_queue_kpi_and_patient_workflow_filter(client, world, report_text):
    pending_review(client, world)
    queue = client.get(f"{REVIEWS}?status=pending", **world.nurse_auth).json()
    assert queue["count"] == 1
    assert queue["results"][0]["patient"]["full_name"] == "Ayesha Khan"
    kpis = client.get("/api/patients/dashboard-kpis/", **world.provider_auth).json()
    assert kpis["workflow"]["lab_review"] == 1
    listed = client.get("/api/patients/?workflow=lab_review", **world.provider_auth).json()
    assert [p["id"] for p in listed["results"]] == [str(world.patient.pk)]
    # The other hospital sees none of it.
    assert client.get(REVIEWS, **world.other_auth).json()["count"] == 0
    assert client.get("/api/patients/dashboard-kpis/", **world.other_auth).json()["workflow"]["lab_review"] == 0


def test_review_shows_the_photo_link_beside_the_fields(client, world, report_text):
    review = pending_review(client, world)
    body = client.get(f"{REVIEWS}{review.pk}/", **world.provider_auth).json()
    assert body["extraction"]["status"] == "ready"
    assert body["name_on_report"] == "Ayesha Khan"
    analytes = {r["analyte"]: r["value"] for r in body["fields"]["results"]}
    assert analytes == {"hemoglobin": "9.4", "fasting_glucose": "97.29", "ferritin": "11"}
    assert body["file_link"]["url"].startswith("http://testserver/media/documents/")
    assert body["file_link"]["expires_in"] == 300


def test_other_hospital_gets_404_on_every_review_route(client, world, report_text):
    review = pending_review(client, world)
    for url in (f"{REVIEWS}{review.pk}/",):
        assert client.get(url, **world.other_auth).status_code == 404
    assert (
        client.patch(
            f"{REVIEWS}{review.pk}/",
            data=json.dumps({"results": []}),
            content_type="application/json",
            **world.other_auth,
        ).status_code
        == 404
    )
    assert post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.other_auth).status_code == 404
    assert post(client, f"{REVIEWS}{review.pk}/reject/", {"reason": "Not hers"}, world.other_auth).status_code == 404
    review.refresh_from_db()
    assert review.status == LabReview.STATUS_PENDING


def test_her_app_cannot_review_or_verify(client, world, report_text):
    review = pending_review(client, world)
    assert client.get(f"{REVIEWS}{review.pk}/", **world.mother_auth).status_code == 403
    assert post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.mother_auth).status_code == 403


# ── Verify ────────────────────────────────────────────────────────────────────


def test_verify_writes_results_and_a_lab_reading_that_rescores_risk(client, world, report_text):
    review = pending_review(client, world)
    before = RiskAssessment.objects.filter(pregnancy=world.pregnancy).count()
    response = post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "verified"

    results = {r.analyte: r for r in LabResult.objects.filter(lab_review=review)}
    assert set(results) == {"hemoglobin", "fasting_glucose", "ferritin"}
    hb = results["hemoglobin"]
    assert hb.value == Decimal("9.40") and hb.unit == "g/dL" and hb.out_of_reference is True
    assert hb.verified_by == world.provider and hb.source_document_id == review.document_id
    glucose = results["fasting_glucose"]
    assert (glucose.original_value, glucose.original_unit) == ("5.4", "mmol/L")
    assert results["ferritin"].vital_reading is None  # stored and trended, not a risk input

    reading = VitalReading.objects.get(source=VitalReading.SOURCE_LAB_REPORT)
    assert reading.hemoglobin == Decimal("9.40") and reading.blood_glucose == Decimal("97.29")
    assert reading.glucose_context == "fasting"
    assert timezone.localtime(reading.recorded_at).date() <= timezone.now().date() - timedelta(days=2)
    assert hb.vital_reading == reading and glucose.vital_reading == reading
    # The normal post_save scoring ran: one assessment for this reading.
    assert RiskAssessment.objects.filter(pregnancy=world.pregnancy).count() == before + 1
    assert body["reading"]["risk_assessment_id"] == str(reading.risk_assessments.get().pk)
    # Phase 7: she hears about it in her app's feed.
    feed = client.get("/api/my-notifications/?type=lab_review_verified", **world.mother_auth).json()["results"]
    assert [(n["message"], n["target"]) for n in feed] == [
        ("Your care team has checked your lab report.", {"kind": "lab_review", "id": str(review.pk)})
    ]


def test_a_later_reading_carries_the_verified_hemoglobin_forward(client, world, report_text):
    review = pending_review(client, world)
    post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth)
    response = post(
        client,
        f"/api/pregnancies/{world.pregnancy.pk}/readings/",
        {"systolic_bp": 118, "diastolic_bp": 76, "heart_rate": 82, "source": "manual"},
        world.nurse_auth,
    )
    assert response.status_code == 201, response.content
    assessment = RiskAssessment.objects.get(reading_id=response.json()["id"])
    carried = assessment.inputs_used["hemoglobin"]
    assert carried["carried_forward"] is True and carried["value"] == 9.4


def test_the_clinician_corrects_values_before_verifying(client, world, report_text):
    review = pending_review(client, world)
    patched = client.patch(
        f"{REVIEWS}{review.pk}/",
        data=json.dumps(
            {
                "collected_on": (timezone.now().date() - timedelta(days=4)).isoformat(),
                "results": [{"analyte": "hemoglobin", "value": "10.4", "unit": "g/dL"}],
            }
        ),
        content_type="application/json",
        **world.nurse_auth,
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["edited_by"]["id"] == str(world.nurse.pk)
    response = post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.nurse_auth)
    assert response.status_code == 200, response.content
    assert list(LabResult.objects.values_list("analyte", "value")) == [("hemoglobin", Decimal("10.40"))]
    assert LabResult.objects.get().collected_on == timezone.now().date() - timedelta(days=4)


def test_verify_validates_units_plausibility_and_dates(client, world, report_text):
    review = pending_review(client, world)
    url = f"{REVIEWS}{review.pk}/verify/"
    today = timezone.now().date()
    cases = [
        ({"results": [{"analyte": "hemoglobin", "value": "45"}], "collected_on": str(today)}, "results[0].value"),
        (
            {"results": [{"analyte": "hemoglobin", "value": "10", "unit": "mmHg"}], "collected_on": str(today)},
            "results[0].unit",
        ),
        ({"results": [{"analyte": "vitamin_q", "value": "1"}], "collected_on": str(today)}, "results[0].analyte"),
        (
            {"results": [{"analyte": "hemoglobin", "value": "10"}], "collected_on": str(today + timedelta(days=2))},
            "collected_on",
        ),
        ({"results": [], "collected_on": str(today)}, "results"),
    ]
    for body, key in cases:
        response = post(client, url, body, world.provider_auth)
        assert response.status_code == 400, (body, response.content)
        assert key in response.json(), (key, response.json())
    assert not LabResult.objects.exists()
    # SI units are accepted and converted.
    ok = post(
        client,
        url,
        {"results": [{"analyte": "hemoglobin", "value": "104", "unit": "g/L"}], "collected_on": str(today)},
        world.provider_auth,
    )
    assert ok.status_code == 200, ok.content
    result = LabResult.objects.get()
    assert (result.value, result.original_value, result.original_unit) == (Decimal("10.40"), "104", "g/L")


def test_verify_twice_is_a_conflict(client, world, report_text):
    review = pending_review(client, world)
    assert post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth).status_code == 200
    assert post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth).status_code == 409
    assert LabResult.objects.count() == 3


def test_a_report_from_before_this_pregnancy_is_results_only(client, world, settings):
    settings.MOMCARE_FAKE_OCR_TEXT = REPORT_TEXT.format(collected=collected(days_ago=200))
    review = pending_review(client, world)
    body = post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth).json()
    assert body["reading"] is None and "before this pregnancy" in body["reading_note"]
    assert LabResult.objects.count() == 3
    assert not VitalReading.objects.filter(source=VitalReading.SOURCE_LAB_REPORT).exists()


def test_the_report_document_cannot_be_deleted_once_results_came_from_it(client, world, report_text):
    review = pending_review(client, world)
    assert client.delete(f"/api/documents/{review.document_id}/", **world.provider_auth).status_code == 409
    post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth)
    response = client.delete(f"/api/documents/{review.document_id}/", **world.provider_auth)
    assert response.status_code == 409
    with bypass_rls():
        assert not MediaAsset.objects.get(pk=review.document_id).is_deleted


# ── Reject ────────────────────────────────────────────────────────────────────


def test_reject_needs_a_reason_and_she_can_read_it(client, world, report_text):
    review = pending_review(client, world)
    assert post(client, f"{REVIEWS}{review.pk}/reject/", {}, world.provider_auth).status_code == 400
    reason = "The photo is cut off; please send the whole report."
    response = post(client, f"{REVIEWS}{review.pk}/reject/", {"reason": reason}, world.provider_auth)
    assert response.status_code == 200
    assert not LabResult.objects.exists()
    mine = client.get(f"{MY_DOCS}{review.document_id}/", **world.mother_auth).json()
    assert mine["lab_review"]["status"] == "rejected"
    assert mine["lab_review"]["reject_reason"] == reason
    # Phase 7: and the reason reaches her feed.
    feed = client.get("/api/my-notifications/?type=lab_review_rejected", **world.mother_auth).json()["results"]
    assert feed[0]["message"] == f"Your lab report could not be accepted: {reason}"
    # Another woman cannot see her document.
    assert client.get(f"{MY_DOCS}{review.document_id}/", **world.other_mother_auth).status_code == 404
    assert client.get(f"{MY_DOCS}{review.document_id}/file-link/", **world.other_mother_auth).status_code == 404


# ── Staff upload, results and trends ──────────────────────────────────────────


def test_staff_upload_and_verify_straight_away(client, world, report_text):
    consent(world.patient)
    response = client.post(
        REVIEWS, data={"file": upload(report_photo_bytes()), "patient": str(world.patient.pk)}, **world.provider_auth
    )
    assert response.status_code == 202, response.content
    review_id = response.json()["id"]
    assert response.json()["source"] == "staff"
    assert not Notification.objects.filter(notification_type="lab_review_pending").exists()
    assert post(client, f"{REVIEWS}{review_id}/verify/", {}, world.provider_auth).status_code == 200


def test_staff_upload_needs_consent_and_own_patient(client, world, report_text):
    response = client.post(
        REVIEWS, data={"file": upload(report_photo_bytes()), "patient": str(world.patient.pk)}, **world.provider_auth
    )
    assert response.status_code == 409
    consent(world.other_patient)
    response = client.post(
        REVIEWS,
        data={"file": upload(report_photo_bytes()), "patient": str(world.other_patient.pk)},
        **world.provider_auth,
    )
    assert response.status_code == 404


def test_results_list_and_trend_scoped_to_the_hospital(client, world, report_text):
    review = pending_review(client, world)
    post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth)
    listed = client.get(f"{RESULTS}?patient={world.patient.pk}&analyte=hemoglobin", **world.nurse_auth).json()
    assert listed["count"] == 1 and listed["results"][0]["value"] == "9.40"
    trend = client.get(f"{RESULTS}trend/?patient={world.patient.pk}&analyte=hemoglobin", **world.nurse_auth).json()
    assert trend["unit"] == "g/dL" and [p["value"] for p in trend["points"]] == ["9.40"]
    assert client.get(f"{RESULTS}trend/?patient={world.patient.pk}", **world.nurse_auth).status_code == 400
    # Hospital B: nothing listed, her trend is "patient not found".
    assert client.get(RESULTS, **world.other_auth).json()["count"] == 0
    assert (
        client.get(f"{RESULTS}trend/?patient={world.patient.pk}&analyte=hemoglobin", **world.other_auth).status_code
        == 404
    )


def test_she_sees_her_own_verified_results_without_staff_details(client, world, report_text):
    review = pending_review(client, world)
    post(client, f"{REVIEWS}{review.pk}/verify/", {}, world.provider_auth)
    mine = client.get("/api/my-lab-results/", **world.mother_auth).json()
    assert mine["count"] == 3
    assert "verified_by" not in mine["results"][0] and "vital_reading_id" not in mine["results"][0]
    trend = client.get("/api/my-lab-results/trend/?analyte=fasting_glucose", **world.mother_auth).json()
    assert [p["value"] for p in trend["points"]] == ["97.29"]
    assert client.get("/api/my-lab-results/", **world.other_mother_auth).json()["count"] == 0


def test_the_manual_reading_endpoint_cannot_claim_a_lab_report_source(client, world):
    response = post(
        client,
        f"/api/pregnancies/{world.pregnancy.pk}/readings/",
        {"hemoglobin": 11, "source": "lab_report"},
        world.nurse_auth,
    )
    assert response.status_code == 400
    assert "source" in response.json()


def test_a_signed_out_session_is_a_clean_401_on_her_routes(client, world):
    # Found by the Postman run: her routes used to open the RLS bypass before
    # authentication, and a revoked session then failed inside that
    # transaction as a 500 instead of a 401.
    assert client.post("/api/auth/sessions/revoke-all/", **world.mother_auth).status_code in (200, 204)
    for url in (MY_DOCS, "/api/my-lab-results/", "/api/my-profile/extractions/00000000-0000-0000-0000-000000000000/"):
        response = client.get(url, **world.mother_auth)
        assert response.status_code == 401, (url, response.status_code)


# ── Vital signs a report prints (9 Dec 2026) ──────────────────────────────────


def _verify(client, world, review, results, *, days_ago=1, auth=None):
    body = {"results": results, "collected_on": str(timezone.now().date() - timedelta(days=days_ago))}
    return post(client, f"{REVIEWS}{review.pk}/verify/", body, auth or world.provider_auth)


VITALS = [
    {"analyte": "hemoglobin", "value": "11.2"},
    {"analyte": "systolic_bp", "value": "128"},
    {"analyte": "diastolic_bp", "value": "82"},
    {"analyte": "heart_rate", "value": "88"},
    {"analyte": "respiratory_rate", "value": "18"},
    {"analyte": "temperature", "value": "98.6"},
    {"analyte": "spo2", "value": "98"},
]


def test_verify_stores_every_vital_a_report_prints_in_the_one_reading(client, world, report_text):
    review = pending_review(client, world)
    before = RiskAssessment.objects.filter(pregnancy=world.pregnancy).count()
    response = _verify(client, world, review, VITALS)
    assert response.status_code == 200, response.content
    reading = VitalReading.objects.get(source=VitalReading.SOURCE_LAB_REPORT)
    assert (reading.systolic_bp, reading.diastolic_bp) == (Decimal("128.00"), Decimal("82.00"))
    assert (reading.heart_rate, reading.respiratory_rate) == (Decimal("88.00"), Decimal("18.00"))
    assert (reading.body_temp_f, reading.spo2, reading.hemoglobin) == (
        Decimal("98.60"),
        Decimal("98.00"),
        Decimal("11.20"),
    )
    assert reading.recorded_by == world.provider
    # One reading, scored once by the normal signal, every result pointing at it.
    assert VitalReading.objects.filter(source=VitalReading.SOURCE_LAB_REPORT).count() == 1
    assert RiskAssessment.objects.filter(pregnancy=world.pregnancy).count() == before + 1
    assert set(LabResult.objects.filter(vital_reading=reading).values_list("analyte", flat=True)) == {
        r["analyte"] for r in VITALS
    }
    shown = response.json()["reading"]
    assert (shown["systolic_bp"], shown["diastolic_bp"], shown["heart_rate"]) == ("128.00", "82.00", "88.00")
    assert shown["body_temp_f"] == "98.60" and shown["spo2"] == "98.00"


def test_a_vital_in_another_unit_is_converted_and_the_printed_value_kept(client, world, report_text):
    review = pending_review(client, world)
    response = _verify(
        client,
        world,
        review,
        [
            {"analyte": "temperature", "value": "37.5", "unit": "°C"},
            {"analyte": "systolic_bp", "value": "16", "unit": "kPa"},
            {"analyte": "diastolic_bp", "value": "10", "unit": "kPa"},
        ],
    )
    assert response.status_code == 200, response.content
    reading = VitalReading.objects.get(source=VitalReading.SOURCE_LAB_REPORT)
    assert reading.body_temp_f == Decimal("99.50")
    assert (reading.systolic_bp, reading.diastolic_bp) == (Decimal("120.01"), Decimal("75.01"))
    temperature = LabResult.objects.get(analyte="temperature")
    assert (temperature.original_value, temperature.original_unit, temperature.unit) == ("37.5", "°C", "°F")


def test_blood_pressure_needs_both_numbers_and_the_systolic_above_the_diastolic(client, world, report_text):
    review = pending_review(client, world)
    for results, message in (
        ([{"analyte": "systolic_bp", "value": "128"}], "both"),
        ([{"analyte": "diastolic_bp", "value": "82"}], "both"),
        (
            [{"analyte": "systolic_bp", "value": "80"}, {"analyte": "diastolic_bp", "value": "120"}],
            "higher than diastolic",
        ),
    ):
        response = _verify(client, world, review, results)
        assert response.status_code == 400, (results, response.content)
        assert message in response.json()["results"], response.json()
    assert not LabResult.objects.exists() and not VitalReading.objects.filter(source="lab_report").exists()


def test_an_implausible_vital_is_refused_like_any_other_value(client, world, report_text):
    review = pending_review(client, world)
    for analyte, value, key in (
        ("heart_rate", "400", "results[0].value"),
        ("spo2", "140", "results[0].value"),
        ("respiratory_rate", "2", "results[0].value"),
        ("temperature", "400", "results[0].value"),
    ):
        response = _verify(client, world, review, [{"analyte": analyte, "value": value}])
        assert response.status_code == 400 and key in response.json(), (analyte, response.content)
    assert not LabResult.objects.exists()


def test_a_report_vital_is_scored_and_a_dangerous_one_raises_the_alert(client, world, report_text):
    review = pending_review(client, world)
    response = _verify(
        client,
        world,
        review,
        [{"analyte": "systolic_bp", "value": "168"}, {"analyte": "diastolic_bp", "value": "112"}],
        days_ago=0,
    )
    assert response.status_code == 200, response.content
    assert response.json()["reading"]["final_risk_level"] == "high"
    alert = Alert.objects.get(pregnancy=world.pregnancy, source=Alert.SOURCE_VITALS)
    assert alert.level == "high" and alert.status == Alert.STATUS_OPEN


def test_an_older_report_beside_a_newer_reading_is_scored_but_raises_no_alert(client, world, report_text):
    # She has a normal reading from today; a report from five days ago shows a severe
    # pressure. It stays on her record and in her risk history, and it says so, but it is
    # not a new alarm about a moment that has passed.
    newer = post(
        client,
        f"/api/pregnancies/{world.pregnancy.pk}/readings/",
        {"systolic_bp": 118, "diastolic_bp": 76, "heart_rate": 82, "source": "manual"},
        world.nurse_auth,
    )
    assert newer.status_code == 201, newer.content
    review = pending_review(client, world)
    response = _verify(
        client,
        world,
        review,
        [{"analyte": "systolic_bp", "value": "170"}, {"analyte": "diastolic_bp", "value": "115"}],
        days_ago=5,
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["reading"]["final_risk_level"] == "high"  # scored and kept
    assert "raises no alert" in body["reading_note"]
    assert not Alert.objects.filter(pregnancy=world.pregnancy).exists()
    # Her standing risk is still the newer reading's.
    standing = current_risk(world.pregnancy)
    assert standing is not None and standing.final_risk_level == "low"


def test_an_older_report_does_not_sharpen_a_live_alert_either(client, world, report_text):
    live = post(
        client,
        f"/api/pregnancies/{world.pregnancy.pk}/readings/",
        {"systolic_bp": 150, "diastolic_bp": 96, "heart_rate": 82, "source": "manual"},
        world.nurse_auth,
    )
    assert live.status_code == 201, live.content
    alert = Alert.objects.get(pregnancy=world.pregnancy, source=Alert.SOURCE_VITALS)
    level_before = alert.level
    assert level_before == "medium"
    review = pending_review(client, world)
    response = _verify(
        client,
        world,
        review,
        [{"analyte": "systolic_bp", "value": "175"}, {"analyte": "diastolic_bp", "value": "118"}],
        days_ago=5,
    )
    assert response.status_code == 200, response.content
    alert.refresh_from_db()
    assert alert.level == level_before


def test_the_manual_reading_endpoint_is_still_the_only_way_to_a_manual_reading(client, world, report_text):
    # The report path never lets a clinician type a reading: only OCR-read, human-verified values.
    review = pending_review(client, world)
    response = _verify(client, world, review, [{"analyte": "heart_rate", "value": "88"}], auth=world.mother_auth)
    assert response.status_code in (401, 403, 404)
    assert not VitalReading.objects.filter(source=VitalReading.SOURCE_LAB_REPORT).exists()


# ── Review fixes (12 Dec 2026) ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("row", "field"),
    [
        ({"analyte": "hemoglobin", "value": "11", "unit": 5}, "unit"),  # was a 500
        ({"analyte": "hemoglobin", "value": "11", "unit": ["g/dL"]}, "unit"),
        ({"analyte": "hemoglobin", "value": "11", "reference_low": "1e9"}, "reference_low"),  # overflowed the column
    ],
    ids=["number-unit", "list-unit", "huge-reference"],
)
def test_verify_refuses_a_bad_unit_or_reference_with_400(client, world, report_text, row, field):
    review = pending_review(client, world)
    body = {"collected_on": str(timezone.now().date() - timedelta(days=3)), "results": [row]}
    response = post(client, f"{REVIEWS}{review.pk}/verify/", body, world.provider_auth)
    assert response.status_code == 400, response.content
    assert field in json.dumps(response.json())
    assert not LabResult.objects.filter(lab_review=review).exists()


@pytest.mark.parametrize("value", ["1e30", "123456789012345678901234567890"])
def test_verify_with_a_huge_value_is_a_400(client, world, report_text, value):
    """quantize() of a 30-digit value raised InvalidOperation: a 500 on Verify."""
    review = pending_review(client, world)
    response = _verify(client, world, review, [{"analyte": "hemoglobin", "value": value}])
    assert response.status_code == 400 and "results[0].value" in response.json(), response.content
    assert not LabResult.objects.exists()


def test_an_edit_on_a_stale_copy_never_overwrites_a_verified_review(client, world, report_text):
    """A PATCH racing Verify: its copy still read 'pending', and its draft
    fields replaced the verified ones."""
    from momcare_platform.modules.pregnancy.labs import services as lab_services  # noqa: PLC0415

    review = pending_review(client, world)
    stale = LabReview.objects.get(pk=review.pk)
    assert _verify(client, world, review, [{"analyte": "hemoglobin", "value": "11.2"}]).status_code == 200
    verified_fields = LabReview.objects.get(pk=review.pk).fields

    with pytest.raises(lab_services.LabReviewError):
        lab_services.save_fields(stale, fields={"draft": "overwrite"}, by=world.provider)

    assert LabReview.objects.get(pk=review.pk).fields == verified_fields


def test_review_batch41_a_newer_reading_that_never_measured_hb_does_not_silence_it(client, world, report_text):
    """A BP-only reading today says nothing about her haemoglobin: an older
    report's severe Hb still raises its alert."""
    newer = post(
        client,
        f"/api/pregnancies/{world.pregnancy.pk}/readings/",
        {"systolic_bp": 118, "diastolic_bp": 76, "heart_rate": 82, "source": "manual"},
        world.nurse_auth,
    )
    assert newer.status_code == 201, newer.content
    review = pending_review(client, world)
    response = _verify(client, world, review, [{"analyte": "hemoglobin", "value": "6.5"}], days_ago=2)
    assert response.status_code == 200, response.content
    assert "raises no alert" not in (response.json().get("reading_note") or "")
    assert Alert.objects.filter(pregnancy=world.pregnancy, status__in=Alert.LIVE_STATUSES).exists()


def test_her_document_list_never_names_the_staff_uploader(client, world, report_text):
    """Review batch 43: a staff upload carried the clinician's user id (and
    e-mail when unnamed) in her app's document list."""
    from momcare_platform.core.media.models import MediaAsset

    review = pending_review(client, world)
    mine = client.get(f"{MY_DOCS}{review.document_id}/", **world.mother_auth).json()
    assert mine["uploaded_by"]["name"] == "You"

    MediaAsset.objects.filter(pk=review.document_id).update(uploaded_by=world.provider)
    body = client.get(f"{MY_DOCS}{review.document_id}/", **world.mother_auth).json()
    assert body["uploaded_by"] == {"id": None, "name": "Your care team"}
    listed = client.get(MY_DOCS, **world.mother_auth).json()
    text = str(listed)
    assert str(world.provider.pk) not in text and world.provider.email not in text
