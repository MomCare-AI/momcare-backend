"""The birth record, the episode's phase and its end (Phase 18, design X1, C3, gap 1).

- recording a birth makes the episode postnatal without ending it;
- the birth record and its babies are validated, editable for 72 hours, never
  lose a baby, and stay inside her hospital;
- ``end_episode`` -- the discharge endpoint and the old status PATCH alike --
  refuses while an alert is live (409 ``live_alerts``), returns a hospital
  band, stamps the discharge; an ended episode raises and climbs no alert;
- her app after the birth and after the discharge.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import escalate_due_alerts, raise_source_alert
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.delivery.tests.conftest import (
    at_weeks,
    birth_body,
    birth_url,
    post,
    put,
    record_birth,
)
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent, RiskAssessment, VitalReading

pytestmark = pytest.mark.django_db

HIGH_BP = {"source": "manual", "systolic_bp": 172, "diastolic_bp": 114}


def discharge_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/discharge/"


def pregnancy_url(pregnancy) -> str:
    return f"/api/patients/{pregnancy.patient_id}/pregnancies/{pregnancy.pk}/"


# ── The birth record ─────────────────────────────────────────────────────────


def test_a_birth_makes_the_episode_postnatal_without_ending_it(client, clinic):
    body = record_birth(client, clinic, hours_ago=30, weeks=39)
    assert body["mode"] == "spontaneous_vaginal" and body["newborns"][0]["birth_weight_category"] == "normal"
    assert body["newborns"][0]["preterm"] is False
    assert body["gestational_age_at_birth"]["weeks"] in (38, 39)
    assert body["is_editable"] is True and body["recorded_by"]["name"]
    pregnancy = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    assert pregnancy.status == Pregnancy.STATUS_ACTIVE and pregnancy.phase == "postnatal"
    detail = client.get(pregnancy_url(pregnancy), **clinic.provider_auth).json()
    assert detail["phase"] == "postnatal" and detail["status"] == "active" and detail["postnatal_day"] in (1, 2)
    # Gestational age is frozen at the birth: a week later she is not "40 weeks pregnant".
    frozen = detail["gestational_age_weeks"]
    at_birth = BirthRecord.objects.get().delivered_on
    Pregnancy.objects.filter(pk=pregnancy.pk).update(edd=pregnancy.edd)  # unchanged EDD
    assert frozen == (280 - (pregnancy.edd - at_birth).days) // 7


def test_the_birth_record_is_read_by_staff_written_by_clinicians(client, clinic):
    url = birth_url(clinic.pregnancy)
    assert client.get(url, **clinic.admin_auth).json()["code"] == "no_birth_record"
    assert put(client, url, clinic.admin_auth, birth_body()).status_code == 403
    at_weeks(clinic.pregnancy, 39)
    assert put(client, url, clinic.nurse_auth, birth_body()).status_code == 201
    assert client.get(url, **clinic.admin_auth).status_code == 200
    assert client.get(url, **clinic.mother_auth).status_code == 403


def test_another_hospital_gets_404_never_403(client, clinic):
    record_birth(client, clinic)
    for url in (
        birth_url(clinic.pregnancy),
        f"/api/pregnancies/{clinic.pregnancy.pk}/pnc-schedule/",
    ):
        assert client.get(url, **clinic.other_provider_auth).status_code == 404
    assert put(client, birth_url(clinic.pregnancy), clinic.other_provider_auth, birth_body()).status_code == 404
    response = post(client, discharge_url(clinic.pregnancy), clinic.other_provider_auth, {"reason": "other"})
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"mode": "by_magic"}, "mode"),
        ({"delivered_at": "2999-01-01T00:00:00Z"}, "delivered_at"),
        ({"complications": ["other"]}, "complications_other"),
        ({"facility_name": "Elsewhere"}, "facility_name"),
        ({"newborns": []}, "newborns"),
        ({"estimated_blood_loss_ml": 9000}, "estimated_blood_loss_ml"),
        ({"surprise": 1}, "surprise"),
        ({"newborns": [{"outcome": "fresh_stillbirth", "breastfed_within_1h": "yes"}]}, "newborns"),
        ({"newborns": [{"outcome": "live_birth", "birth_doses": {"bcg": "maybe"}}]}, "newborns"),
        ({"newborns": [{"outcome": "live_birth", "colour": "red"}]}, "newborns"),
        ({"newborns": [{"outcome": "live_birth"}, {"outcome": "live_birth"}]}, "newborns"),
        ({"newborns": [{"outcome": "live_birth", "birth_weight_g": 90}]}, "newborns"),
    ],
)
def test_bad_birth_input_is_refused_with_the_field_named(client, clinic, change, field):
    at_weeks(clinic.pregnancy, 39)
    response = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, birth_body(**change))
    assert response.status_code == 400, response.content
    assert field in json.dumps(response.json())
    assert not BirthRecord.objects.exists()


def test_a_birth_before_the_pregnancy_began_is_refused(client, clinic):
    at_weeks(clinic.pregnancy, 10)
    response = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, birth_body(hours_ago=24 * 90))
    assert response.status_code == 400 and response.json()["code"] == "before_pregnancy"


def test_corrected_within_72_hours_never_losing_a_baby(client, clinic):
    twins = birth_body(
        newborns=[
            {"order": 1, "outcome": "live_birth", "birth_weight_g": 2300},
            {"order": 2, "outcome": "live_birth", "birth_weight_g": 2100},
        ]
    )
    at_weeks(clinic.pregnancy, 36)
    assert put(client, birth_url(clinic.pregnancy), clinic.provider_auth, twins).status_code == 201
    twins["newborns"][1]["birth_weight_g"] = 2150
    again = put(client, birth_url(clinic.pregnancy), clinic.nurse_auth, twins)
    assert again.status_code == 200
    assert [b["birth_weight_g"] for b in again.json()["newborns"]] == [2300, 2150]
    assert again.json()["newborns"][0]["birth_weight_category"] == "low"
    assert again.json()["updated_by"]["name"]
    assert Newborn.objects.count() == 2
    # Dropping a baby is refused: a newborn is never deleted.
    single = birth_body(newborns=[{"order": 1, "outcome": "live_birth"}])
    dropped = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, single)
    assert dropped.status_code == 400 and dropped.json()["code"] == "newborn_removed"
    assert Newborn.objects.count() == 2
    # After 72 hours the record is read-only.
    BirthRecord.objects.update(created_at=timezone.now() - timedelta(hours=73))
    locked = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, twins)
    assert locked.status_code == 409 and locked.json()["code"] == "birth_record_locked"


def test_a_stillbirth_keeps_no_feeding_or_doses(client, clinic):
    body = record_birth(
        client,
        clinic,
        newborns=[{"order": 1, "outcome": "macerated_stillbirth", "birth_weight_g": 1800, "sex": "male"}],
    )
    baby = body["newborns"][0]
    assert baby["breastfed_within_1h"] is None and baby["birth_doses"] == {}


def test_after_the_birth_an_antenatal_visit_is_refused_and_the_anc_schedule_closes(client, clinic):
    record_birth(client, clinic)
    visit = post(
        client, f"/api/pregnancies/{clinic.pregnancy.pk}/visits/", clinic.provider_auth, {"weight_kg": "62.0"}
    )
    assert visit.status_code == 409 and visit.json()["code"] == "postnatal_phase"
    schedule = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/anc-schedule/", **clinic.provider_auth).json()
    assert {c["status"] for c in schedule["contacts"]} <= {"done", "missed", "not_applicable"}
    reminders = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/", **clinic.provider_auth).json()
    states = {r["code"]: r["state"] for r in reminders["reminders"]}
    assert states["gdm_screen"] == states["td_vaccination"] == states["ifa_counselling"] == "not_applicable"
    assert states["pnc_contact_due"] == "overdue"  # 30 h after the birth, contact 1 (24 h) not held


def test_postnatal_readings_are_scored_by_the_same_engine_and_say_postnatal(client, clinic):
    record_birth(client, clinic, hours_ago=50)
    response = post(client, f"/api/pregnancies/{clinic.pregnancy.pk}/readings/", clinic.provider_auth, {**HIGH_BP})
    assert response.status_code == 201
    assert RiskAssessment.objects.filter(pregnancy=clinic.pregnancy).count() == 1
    risk = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/risk/", **clinic.provider_auth).json()
    assert risk["current"]["phase"] == "postnatal" and risk["current"]["final_risk_level"] == "high"
    assert Alert.objects.filter(pregnancy=clinic.pregnancy, source="vitals").exists()


# ── Ending the episode ───────────────────────────────────────────────────────


def test_discharge_with_a_live_alert_is_409_and_changes_nothing(client, clinic):
    record_birth(client, clinic)
    alert = raise_source_alert(clinic.pregnancy, source="symptom", level="high", reason="Reported danger sign: x")
    assert alert is not None
    response = post(
        client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"reason": "postnatal_care_completed"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "live_alerts" and response.json()["alert_ids"] == [str(alert.pk)]
    pregnancy = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    assert pregnancy.status == "active" and pregnancy.discharged_at is None
    # The old pregnancy-form PATCH goes through the same service (a deliberate
    # change for the live portal): refused too.
    patched = client.patch(
        pregnancy_url(clinic.pregnancy),
        data={"status": "delivered"},
        content_type="application/json",
        **clinic.provider_auth,
    )
    assert patched.status_code == 409 and patched.json()["code"] == "live_alerts"
    assert Pregnancy.objects.get(pk=clinic.pregnancy.pk).status == "active"
    # A clinician resolves it; then the episode ends.
    client.post(f"/api/alerts/{alert.pk}/resolve/", **clinic.provider_auth)
    done = post(
        client,
        discharge_url(clinic.pregnancy),
        clinic.provider_auth,
        {"reason": "postnatal_care_completed", "follow_up": "Review BP at 6 months."},
    )
    assert done.status_code == 200, done.content
    body = done.json()
    assert body["status"] == "delivered" and body["discharge_reason"] == "postnatal_care_completed"
    pregnancy.refresh_from_db()
    assert pregnancy.outcome_date == BirthRecord.objects.get().delivered_on
    assert pregnancy.discharge_note == "Review BP at 6 months." and pregnancy.discharged_by_id == clinic.provider.pk


def test_discharge_returns_a_hospital_band(client, clinic):
    device = Device.objects.create(
        organization=clinic.a.org,
        serial_number="P18-BAND-1",
        assigned_pregnancy=clinic.pregnancy,
        assigned_at=timezone.now(),
        status=Device.STATUS_ASSIGNED,
    )
    record_birth(client, clinic)
    body = post(client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"reason": "other"}).json()
    assert body["returned_devices"] == [{"id": str(device.pk), "serial_number": "P18-BAND-1"}]
    device.refresh_from_db()
    assert device.assigned_pregnancy_id is None and device.status == Device.STATUS_RETURNED
    assert DeviceEvent.objects.filter(device=device, event_type=DeviceEvent.TYPE_UNPAIRED).exists()


def test_discharge_rules(client, clinic):
    url = discharge_url(clinic.pregnancy)
    # No birth: say how it ended.
    assert post(client, url, clinic.provider_auth, {"reason": "other"}).json()["code"] == "status_required"
    assert post(client, url, clinic.admin_auth, {"reason": "other"}).status_code == 403  # clinicians only
    assert post(client, url, clinic.provider_auth, {"reason": "outcome_recorded"}).status_code == 400
    response = post(
        client,
        url,
        clinic.provider_auth,
        {"status": "miscarriage", "reason": "pregnancy_loss", "outcome_date": "2999-01-01"},
    )
    assert response.status_code == 400 and response.json()["code"] == "future_date"
    ended = post(client, url, clinic.provider_auth, {"status": "miscarriage", "reason": "pregnancy_loss"})
    assert ended.status_code == 200 and ended.json()["outcome_date"] == timezone.localdate().isoformat()
    again = post(client, url, clinic.provider_auth, {"status": "miscarriage", "reason": "pregnancy_loss"})
    assert again.status_code == 409 and again.json()["code"] == "episode_ended"


def test_with_a_birth_the_episode_ends_as_delivered_or_stillbirth(client, clinic):
    record_birth(client, clinic)
    response = post(
        client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"status": "miscarriage", "reason": "other"}
    )
    assert response.status_code == 400 and response.json()["code"] == "status_conflicts_with_birth"


def test_the_old_patch_ends_the_episode_through_the_same_service(client, clinic):
    response = client.patch(
        pregnancy_url(clinic.pregnancy),
        data={"status": "delivered", "outcome_date": timezone.localdate().isoformat()},
        content_type="application/json",
        **clinic.admin_auth,
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "delivered" and body["discharge_reason"] == "outcome_recorded"
    assert body["discharged_at"] is not None
    # Re-opening is a correction: the stamp goes.
    reopened = client.patch(
        pregnancy_url(clinic.pregnancy),
        data={"status": "active"},
        content_type="application/json",
        **clinic.admin_auth,
    )
    assert reopened.json()["discharged_at"] is None and reopened.json()["discharge_reason"] == ""


def test_an_ended_episode_raises_and_climbs_no_alert(client, clinic):
    post(client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"status": "delivered", "reason": "other"})
    pregnancy = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    # A reading filed on the ended episode is scored and kept, but alerts nobody.
    reading = VitalReading.objects.create(
        pregnancy=pregnancy, systolic_bp=180, diastolic_bp=120, source="manual", recorded_at=timezone.now()
    )
    assert RiskAssessment.objects.filter(reading=reading, final_risk_level="high").exists()
    assert not Alert.objects.filter(pregnancy=pregnancy).exists()
    assert raise_source_alert(pregnancy, source="symptom", level="high", reason="late report") is None
    # A stranded live alert from before this rule does not climb either.
    Alert.objects.create(pregnancy=pregnancy, source="lab", level="high", tier=1, reason_text="legacy")
    Alert.objects.filter(pregnancy=pregnancy).update(raised_at=timezone.now() - timedelta(hours=5))
    assert escalate_due_alerts() == 0
    assert Alert.objects.get(pregnancy=pregnancy).tier == 1


# ── Her app ──────────────────────────────────────────────────────────────────


def test_her_birth_record_and_home_after_the_birth(client, clinic):
    assert client.get("/api/my-birth-record/", **clinic.mother_auth).json()["code"] == "no_birth_record"
    record_birth(client, clinic, hours_ago=30)
    mine = client.get("/api/my-birth-record/", **clinic.mother_auth)
    assert mine.status_code == 200
    body = mine.json()
    assert set(body) == {
        "delivered_at",
        "postnatal_day",
        "mode",
        "mode_display",
        "babies",
        "pnc_schedule",
        "next_check_up",
    }
    assert body["babies"] == [{"order": 1, "sex": "female", "birth_weight_g": 3100, "outcome": "live_birth"}]
    assert [c["status"] for c in body["pnc_schedule"]] == ["overdue", "upcoming", "upcoming", "upcoming"]
    assert "notes" not in json.dumps(body) and "apgar" not in json.dumps(body)
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert home["pregnancy"]["phase"] == "postnatal" and home["pregnancy"]["week"] is None
    assert home["pregnancy"]["postnatal_day"] in (1, 2) and home["tips"] == []
    assert home["next_contact"]["number"] == 1 and home["next_contact"]["message"]["en"]
    # Another woman's birth is not hers.
    assert client.get("/api/my-birth-record/", **clinic.neighbour_auth).status_code == 404


def test_after_her_discharge_she_is_still_enrolled(client, clinic):
    record_birth(client, clinic)
    post(client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"reason": "postnatal_care_completed"})
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert home["enrolled"] is True and home["pregnancy"] is None and home["active_pregnancy"] is None
    assert home["last_episode"]["status"] == "delivered"
    # Her birth record stays readable after the discharge.
    assert client.get("/api/my-birth-record/", **clinic.mother_auth).status_code == 200


def test_the_patient_list_costs_a_fixed_number_of_queries_with_births(client, clinic):
    from momcare_platform.core.media.tests.fixtures import enrolled_mother  # noqa: PLC0415

    record_birth(client, clinic)

    def selects() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get("/api/patients/", **clinic.admin_auth).status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    selects()
    before = selects()
    for n in range(3):
        mother = enrolled_mother(clinic.a.org, f"born{n}@clinic.test", first_name=f"Born{n}")
        mother.refresh_from_db()
        BirthRecord.objects.create(
            organization=clinic.a.org,
            patient=mother,
            pregnancy=mother.current_pregnancy,
            delivered_at=timezone.now() - timedelta(hours=5),
            place="home",
            mode="spontaneous_vaginal",
            recorded_by=clinic.provider,
        )
    assert selects() == before


def test_a_birth_dated_before_an_antenatal_visit_is_refused(client, clinic):
    """An antenatal visit at 10:00 and then a birth recorded at 08:00 the same
    day put an antenatal visit after the birth."""
    at_weeks(clinic.pregnancy, 39)
    visit = post(
        client, f"/api/pregnancies/{clinic.pregnancy.pk}/visits/", clinic.provider_auth, {"weight_kg": "62.0"}
    )
    assert visit.status_code == 201, visit.content
    response = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, birth_body(hours_ago=2))
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "after_antenatal_visit"
    assert not BirthRecord.objects.exists()


def test_an_ended_episode_cannot_be_relabelled_by_patch(client, clinic):
    """Ended -> ended went past end_episode's checks: a live birth became a
    miscarriage with an outcome date in 2030."""
    record_birth(client, clinic)
    assert post(client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"reason": "other"}).status_code == 200
    response = client.patch(
        pregnancy_url(clinic.pregnancy),
        data={"status": "miscarriage", "outcome_date": "2030-01-01"},
        content_type="application/json",
        **clinic.admin_auth,
    )
    assert response.status_code == 409 and response.json()["code"] == "episode_ended"
    pregnancy = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    assert pregnancy.status == "delivered" and str(pregnancy.outcome_date) != "2030-01-01"
    # Sending the same values back (the portal's form does) is still fine.
    same = client.patch(
        pregnancy_url(clinic.pregnancy),
        data={"status": "delivered", "notes": "Seen at discharge."},
        content_type="application/json",
        **clinic.admin_auth,
    )
    assert same.status_code == 200, same.content


def test_a_birth_is_refused_on_an_episode_ended_while_the_request_ran(clinic):
    """The view's copy said active; a discharge committed meanwhile. The
    service re-reads the episode under a lock instead of trusting that copy."""
    from momcare_platform.modules.pregnancy.delivery import services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery.services import EpisodeError  # noqa: PLC0415

    at_weeks(clinic.pregnancy, 39)
    stale = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    Pregnancy.objects.filter(pk=stale.pk).update(status=Pregnancy.STATUS_MISCARRIAGE)
    with pytest.raises(EpisodeError) as refused:
        services.save_birth_record(
            stale, {"delivered_at": timezone.now() - timedelta(hours=2)}, [], by=clinic.provider
        )
    assert refused.value.code == "pregnancy_not_active"
    assert not BirthRecord.objects.exists()


def test_discharge_frees_her_ngo_band_from_the_ended_pregnancy_and_keeps_the_loan(client, clinic):
    """An NGO band lent to her stays with her, but left on the ended pregnancy
    she could never pair it again (12 Dec 2026)."""
    from momcare_platform.core.ngo.tests.fixtures import make_ngo  # noqa: PLC0415

    ngo = make_ngo(band_code="DQ")
    device = Device.objects.create(
        owner_ngo=ngo.ngo,
        ngo_status=Device.NGO_DEPLOYED,
        serial_number="P18-NGO-1",
        assigned_pregnancy=clinic.pregnancy,
        assigned_at=timezone.now(),
        status=Device.STATUS_ASSIGNED,
    )
    record_birth(client, clinic)
    body = post(client, discharge_url(clinic.pregnancy), clinic.provider_auth, {"reason": "other"}).json()
    assert body["returned_devices"] == []
    device.refresh_from_db()
    assert device.assigned_pregnancy_id is None and device.status == Device.STATUS_IN_STOCK
    assert device.ngo_status == Device.NGO_DEPLOYED  # still on her loan
