"""Symptom / danger-sign reports (Phase 8, MC-026, D19)."""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone

from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.symptoms import catalogue
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

MINE = "/api/my-symptoms/"
STAFF = "/api/symptom-reports/"


def report(client, auth, **body):
    return client.post(MINE, data=body, content_type="application/json", **auth)


def test_catalogue_lists_every_sign_in_both_languages_with_severity(client, clinic):
    body = client.get("/api/meta/danger-signs/", **clinic.mother_auth).json()
    codes = {s["code"] for s in body["signs"]}
    assert {"vaginal_bleeding", "convulsions", "reduced_fetal_movement", "swelling_face_hands_legs"} <= codes
    for sign in body["signs"]:
        assert sign["label_en"] and sign["label_ur"] and sign["severity"] in ("emergency", "urgent")
        assert "PCPNC" in sign["source"]
    assert "obstetrician" in body["notice"]


def test_an_emergency_sign_raises_a_high_symptom_alert_and_never_touches_risk(client, clinic):
    assessments_before = RiskAssessment.objects.count()
    response = report(client, clinic.mother_auth, signs=["vaginal_bleeding"], note="Started an hour ago")
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["severity"] == "emergency"
    assert body["care_team_alerted"] is True
    assert body["advice"]["en"].startswith("Go to the hospital")
    # Hers carries no alert internals or vitals.
    assert "alert_id" not in body and "vitals_snapshot" not in body

    alert = Alert.objects.get(pregnancy=clinic.pregnancy)
    assert alert.source == Alert.SOURCE_SYMPTOM
    assert alert.level == Alert.LEVEL_HIGH
    assert alert.assessment_id is None
    assert alert.reasons == ["Reported danger sign: Vaginal bleeding"]
    # D19: no risk assessment was written by a symptom.
    assert RiskAssessment.objects.count() == assessments_before
    # Her assigned provider hears through the alert ladder; she gets a receipt.
    assert Notification.objects.filter(recipient=clinic.provider, notification_type="alert_raised").exists()
    assert Notification.objects.filter(
        recipient=clinic.patient.user, notification_type="symptom_received", related_object_id=body["id"]
    ).exists()


def test_a_worse_sign_sharpens_the_one_live_symptom_alert(client, clinic):
    report(client, clinic.mother_auth, signs=["swelling_face_hands_legs"])
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source="symptom")
    assert alert.level == "medium"
    report(client, clinic.mother_auth, signs=["convulsions"])
    report(client, clinic.mother_auth, signs=["fever"])
    alerts = Alert.objects.filter(pregnancy=clinic.pregnancy, source="symptom")
    assert alerts.count() == 1
    alert.refresh_from_db()
    assert alert.level == "high"
    assert "Convulsions" in alert.reason_text and "Fever" in alert.reason_text
    kinds = list(alert.events.values_list("kind", flat=True))
    assert "worsened" in kinds and "updated" in kinds
    assert SymptomReport.objects.filter(alert=alert).count() == 3


def test_a_note_without_a_danger_sign_reaches_the_care_team_without_an_alert(client, clinic):
    response = report(client, clinic.mother_auth, note="Feeling tired after walking")
    assert response.status_code == 201
    assert response.json()["severity"] == "none"
    assert response.json()["care_team_alerted"] is False
    assert not Alert.objects.filter(pregnancy=clinic.pregnancy).exists()
    assert Notification.objects.filter(recipient=clinic.provider, notification_type="symptom_reported").exists()


def test_validation(client, clinic):
    assert report(client, clinic.mother_auth).status_code == 400
    assert report(client, clinic.mother_auth, note="   ").status_code == 400
    assert report(client, clinic.mother_auth, signs=["headache_mild"]).status_code == 400
    assert report(client, clinic.mother_auth, note="x" * 1001).status_code == 400
    assert not SymptomReport.objects.exists()


def test_the_vitals_snapshot_is_her_latest_reading_at_that_moment(client, clinic):
    VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        systolic_bp=118,
        diastolic_bp=76,
        heart_rate=82,
    )
    response = report(client, clinic.mother_auth, signs=["fever"])
    snapshot = SymptomReport.objects.get(pk=response.json()["id"]).vitals_snapshot
    assert snapshot is not None
    assert snapshot["values"]["systolic_bp"] in ("118.00", 118, "118")
    assert snapshot["final_risk_level"] in ("low", "medium", "high")
    # Without a reading it stays absent -- never a made-up normal.
    other = report(client, clinic.neighbour_auth, signs=["fever"])
    assert SymptomReport.objects.get(pk=other.json()["id"]).vitals_snapshot is None


def test_before_enrolment_she_cannot_report(client, clinic, auth):
    user = User.objects.create_user(
        email="newcomer@clinic.test",
        password="MotherPass!2026",
        first_name="Nida",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
    )
    user.is_email_verified = True
    user.save()
    response = report(client, auth(user.email, "MotherPass!2026"), signs=["fever"])
    assert response.status_code == 403
    assert response.json()["code"] == "enrolment_required"


def test_staff_list_and_get_are_scoped_to_their_hospital(client, clinic):
    mine = report(client, clinic.mother_auth, signs=["fever"]).json()
    theirs = report(client, clinic.other_mother_auth, signs=["fever"]).json()

    listed = client.get(STAFF, **clinic.nurse_auth).json()
    assert [r["id"] for r in listed["results"]] == [mine["id"]]
    detail = client.get(f"{STAFF}{mine['id']}/", **clinic.nurse_auth).json()
    assert detail["alert_level"] == "medium" and detail["patient_name"]
    # Another hospital's report is 404, never 403.
    assert client.get(f"{STAFF}{theirs['id']}/", **clinic.nurse_auth).status_code == 404
    assert client.get(f"{STAFF}{mine['id']}/", **clinic.other_auth).status_code == 404
    # Filters.
    assert client.get(f"{STAFF}?severity=emergency", **clinic.nurse_auth).json()["count"] == 0
    assert client.get(f"{STAFF}?patient={clinic.patient.pk}", **clinic.nurse_auth).json()["count"] == 1
    assert client.get(f"{STAFF}?assigned_to=me", **clinic.provider_auth).json()["count"] == 1
    assert client.get(f"{STAFF}?from=2026-13-01", **clinic.nurse_auth).status_code == 400


def test_patients_reach_only_their_own_reports(client, clinic):
    mine = report(client, clinic.mother_auth, signs=["fever"]).json()
    assert client.get(STAFF, **clinic.mother_auth).status_code == 403
    assert client.get(f"{MINE}{mine['id']}/", **clinic.neighbour_auth).status_code == 404
    assert client.get(MINE, **clinic.neighbour_auth).json()["count"] == 0
    assert client.get(f"{MINE}{mine['id']}/", **clinic.mother_auth).status_code == 200


def test_only_a_clinician_closes_a_symptom_alert(client, clinic):
    report(client, clinic.mother_auth, signs=["severe_abdominal_pain"])
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source="symptom")
    url = f"/api/alerts/{alert.pk}/resolve/"
    assert client.post(url, content_type="application/json", **clinic.admin_auth).status_code == 403
    assert client.post(url, content_type="application/json", **clinic.provider_auth).status_code == 200
    alert.refresh_from_db()
    assert alert.status == "resolved"


def test_every_sign_has_a_known_severity():
    assert all(
        sign.severity in (catalogue.SEVERITY_EMERGENCY, catalogue.SEVERITY_URGENT) for sign in catalogue.DANGER_SIGNS
    )
    assert catalogue.worst_severity(["fever", "convulsions"]) == "emergency"
    assert catalogue.worst_severity([]) == "none"


def test_a_replayed_client_id_files_the_report_once(client, clinic):
    """An offline retry filed her report twice (and told her twice)."""
    import uuid  # noqa: PLC0415

    key = str(uuid.uuid4())
    first = report(client, clinic.mother_auth, note="Headache since morning", client_id=key)
    assert first.status_code == 201 and first.json()["sync_status"] == "created"
    told = Notification.objects.filter(recipient=clinic.patient.user).count()

    again = report(client, clinic.mother_auth, note="Headache since morning", client_id=key)

    assert again.status_code == 200, again.content
    assert again.json()["sync_status"] == "duplicate" and again.json()["id"] == first.json()["id"]
    assert SymptomReport.objects.count() == 1
    assert Notification.objects.filter(recipient=clinic.patient.user).count() == told
    assert report(client, clinic.neighbour_auth, note="Tired", client_id=key).status_code == 201


def test_her_report_detail_uses_the_same_published_wording_as_her_list(client, clinic, monkeypatch):
    from momcare_platform.modules.pregnancy.symptoms import content as symptom_content  # noqa: PLC0415

    sign = next(code for code in catalogue.allowed_codes(clinic.pregnancy.phase))
    created = report(client, clinic.mother_auth, signs=[sign]).json()
    real = symptom_content.display_texts

    def published():
        return {**real(), sign: {"label_en": "Published wording", "label_ur": "Published wording"}}

    monkeypatch.setattr(symptom_content, "display_texts", published)
    listed = client.get(MINE, **clinic.mother_auth).json()["results"][0]
    detail = client.get(f"{MINE}{created['id']}/", **clinic.mother_auth).json()
    assert detail["signs"] == listed["signs"]
    assert "Published wording" in str(detail["signs"])
