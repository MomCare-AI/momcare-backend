"""Steady alerts, alert sources and the 48-hour watch (Phase 3, D17/D19, MC-013)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.alerts import escalation
from momcare_platform.modules.pregnancy.alerts import services as alert_services
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db

NORMAL = {
    "systolic_bp": 118,
    "diastolic_bp": 76,
    "body_temp_f": 98.2,
    "heart_rate": 82,
    "hemoglobin": 12.1,
    "blood_glucose": 92,
    "glucose_context": "random",
    "stress_score": 3,
    "phys_activity_score": 6,
    "spo2": 98,
}
# Model Low (same inputs as NORMAL); the net's SpO2 < 95 line makes it High.
NET_HIGH = {**NORMAL, "spo2": 92}


@pytest.fixture
def setup(make_hospital, make_staff):
    def _make(name="Steady Hospital"):
        hospital = make_hospital(name)
        doctor = make_staff(hospital.org, settings.ROLE_PROVIDER, f"doc@{name.split()[0].lower()}.test")
        nurse = make_staff(hospital.org, settings.ROLE_NURSE, f"nurse@{name.split()[0].lower()}.test")
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Ayesha", "last_name": "Bibi", "date_of_birth": date(1996, 4, 12)},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=30)},
        )
        pregnancy = patient.current_pregnancy
        pregnancy.provider = doctor.staff
        pregnancy.save(update_fields=["provider", "updated_at"])
        return hospital, doctor, nurse, pregnancy

    return _make


def reading(pregnancy, values, *, minutes_ago):
    return VitalReading.objects.create(
        pregnancy=pregnancy,
        recorded_at=timezone.now() - timedelta(minutes=minutes_ago),
        source=VitalReading.SOURCE_MANUAL,
        **values,
    )


def live_alert(pregnancy):
    return Alert.objects.filter(pregnancy=pregnancy, status__in=Alert.LIVE_STATUSES).first()


# ── Steady alerts (D17) ─────────────────────────────────────────────────────


def test_one_normal_reading_does_not_close_an_alert(setup):
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    reading(pregnancy, NORMAL, minutes_ago=50)

    assert live_alert(pregnancy) is not None


def test_sustained_normal_closes_it_as_recovered(setup):
    """30 minutes AND at least 6 Low readings after the newest abnormal one."""
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    for minutes_ago in (55, 50, 45, 40, 35):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)
    assert live_alert(pregnancy) is not None, "five Low readings are not enough"

    last = reading(pregnancy, NORMAL, minutes_ago=29)  # sixth Low, 31 minutes after the trigger

    alert = Alert.objects.get(pregnancy=pregnancy)
    assert alert.status == Alert.STATUS_RESOLVED
    assert alert.resolution == Alert.RESOLUTION_RECOVERED
    assert alert.resolved_by is None
    closed = alert.events.get(kind=AlertEvent.KIND_RESOLVED)
    assert closed.reading == last
    assert closed.rule == "sustained normal"


def test_six_lows_inside_thirty_minutes_are_not_enough(setup):
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    for minutes_ago in (58, 56, 54, 52, 50, 48, 46):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)

    assert live_alert(pregnancy) is not None


def test_thirty_minutes_with_too_few_readings_is_not_enough(setup):
    """Two Low readings 40 minutes after the trigger: long enough, too few."""
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    reading(pregnancy, NORMAL, minutes_ago=25)
    reading(pregnancy, NORMAL, minutes_ago=20)

    assert live_alert(pregnancy) is not None


def test_an_abnormal_reading_restarts_the_count(setup):
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=90)
    for minutes_ago in (85, 80, 75, 70, 65):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)
    reading(pregnancy, NET_HIGH, minutes_ago=60)  # back up
    for minutes_ago in (55, 50):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)

    alert = live_alert(pregnancy)
    assert alert is not None
    assert alert.last_trigger_recorded_at == VitalReading.objects.filter(spo2=92).latest("recorded_at").recorded_at


def test_an_older_reading_can_never_close_a_newer_alert(setup):
    """Seven late, backdated Low readings from BEFORE the trigger arrive after
    it. Counted, they would make a single fresh Low 35 minutes later look like
    sustained recovery; they must not count."""
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=40)
    for minutes_ago in (120, 110, 100, 90, 80, 70, 60):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)
    assert live_alert(pregnancy) is not None

    reading(pregnancy, NORMAL, minutes_ago=5)

    assert live_alert(pregnancy) is not None


def test_a_clinician_can_still_close_it_at_once(client, setup, auth):
    _, doctor, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    alert = live_alert(pregnancy)

    response = client.post(f"/api/alerts/{alert.id}/resolve/", **auth(doctor.email))

    assert response.status_code == 200
    alert.refresh_from_db()
    assert alert.status == Alert.STATUS_RESOLVED


# ── Alert events name the reading and the rule ──────────────────────────────


def test_raise_and_worsen_name_the_reading_and_rule(setup):
    _, _, _, pregnancy = setup()
    medium = reading(pregnancy, {**NORMAL, "heart_rate": 110}, minutes_ago=20)
    alert = live_alert(pregnancy)
    assert alert.level == "medium"
    raised = alert.events.get(kind=AlertEvent.KIND_RAISED)
    assert raised.reading == medium
    assert raised.rule == "Heart rate above the normal maximum 100 /min"

    high = reading(pregnancy, NET_HIGH, minutes_ago=10)
    worsened = alert.events.get(kind=AlertEvent.KIND_WORSENED)
    assert worsened.reading == high
    assert worsened.rule == "Oxygen saturation (SpO2) below 95 %"


def test_medium_alerts_climb_on_the_60_and_180_minute_ladder(setup):
    _, _, _, pregnancy = setup()
    reading(pregnancy, {**NORMAL, "heart_rate": 110}, minutes_ago=1)
    alert = live_alert(pregnancy)

    alert_services.escalate_due_alerts(now=timezone.now() + timedelta(minutes=30))
    alert.refresh_from_db()
    assert alert.tier == escalation.TIER_CLINICIAN
    alert_services.escalate_due_alerts(now=timezone.now() + timedelta(minutes=61))
    alert.refresh_from_db()
    assert alert.tier == escalation.TIER_WARD
    alert_services.escalate_due_alerts(now=timezone.now() + timedelta(minutes=181))
    alert.refresh_from_db()
    assert alert.tier == escalation.TIER_ADMIN


# ── Sources (D19) ──────────────────────────────────────────────────────────


def test_one_live_alert_per_pregnancy_per_source(setup):
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    vitals = live_alert(pregnancy)
    assert vitals.source == Alert.SOURCE_VITALS

    # A symptom alert may live beside it, with no assessment behind it ...
    symptom = Alert.objects.create(pregnancy=pregnancy, source=Alert.SOURCE_SYMPTOM, level="medium")
    assert symptom.assessment is None
    # ... but not a second symptom alert.
    with pytest.raises(IntegrityError), transaction.atomic():
        Alert.objects.create(pregnancy=pregnancy, source=Alert.SOURCE_SYMPTOM, level="high")


def test_vitals_recovery_never_touches_another_sources_alert(setup):
    _, _, _, pregnancy = setup()
    symptom = Alert.objects.create(pregnancy=pregnancy, source=Alert.SOURCE_SYMPTOM, level="high")
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    for minutes_ago in (55, 50, 45, 40, 35, 29):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)

    symptom.refresh_from_db()
    assert symptom.status == Alert.STATUS_OPEN
    assert Alert.objects.get(pregnancy=pregnancy, source=Alert.SOURCE_VITALS).status == Alert.STATUS_RESOLVED


def test_the_alert_list_filters_by_source(client, setup, auth):
    hospital, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    Alert.objects.create(pregnancy=pregnancy, source=Alert.SOURCE_SOS, level="high")
    headers = auth(hospital.admin.email)

    body = client.get("/api/alerts/?source=sos", **headers).json()
    assert [row["source"] for row in body["results"]] == ["sos"]
    assert client.get("/api/alerts/", **headers).json()["count"] == 2


# ── Carried-forward values do not re-raise what a clinician handled ─────────


def test_a_handled_carried_value_does_not_raise_again(client, setup, auth):
    _, doctor, _, pregnancy = setup()
    reading(pregnancy, {"hemoglobin": 9.0}, minutes_ago=120)  # anaemia, Medium
    alert = live_alert(pregnancy)
    assert alert is not None
    client.post(f"/api/alerts/{alert.id}/resolve/", **auth(doctor.email))

    # Her hemoglobin is still carried forward (and still Medium) on later
    # readings, but nothing new has happened: no new alert, and no watch breach.
    later = reading(pregnancy, {"systolic_bp": 118, "diastolic_bp": 76}, minutes_ago=5)
    assessment = later.risk_assessments.get()
    assert assessment.final_risk_level in ("medium", "high")
    assert live_alert(pregnancy) is None


# ── The 48-hour watch (MC-013) ───────────────────────────────────────────────


def test_resolving_starts_a_48_hour_watch(client, setup, auth):
    _, doctor, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    alert = live_alert(pregnancy)

    client.post(f"/api/alerts/{alert.id}/resolve/", **auth(doctor.email))

    pregnancy.refresh_from_db()
    alert.refresh_from_db()
    assert pregnancy.watch_until == alert.resolved_at + timedelta(hours=48)
    assert pregnancy.on_watch is True


def test_a_breach_during_the_watch_is_high_and_tells_tiers_1_and_2(client, setup, auth):
    _, doctor, nurse, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=30)
    client.post(f"/api/alerts/{live_alert(pregnancy).id}/resolve/", **auth(doctor.email))

    # A Medium-only safety-net breach (heart rate 110) during the watch ...
    reading(pregnancy, {**NORMAL, "heart_rate": 110}, minutes_ago=1)

    alert = live_alert(pregnancy)
    assert alert.level == "high"
    assert alert.raised_during_watch is True
    assert alert.tier == escalation.TIER_WARD
    notified = list(alert.events.filter(kind=AlertEvent.KIND_NOTIFIED).values_list("tier", flat=True))
    assert notified == [escalation.TIER_CLINICIAN, escalation.TIER_WARD]
    assert alert.events.get(kind=AlertEvent.KIND_RAISED).detail.startswith("48-hour watch")
    # The risk level itself is not changed by the watch.
    assert alert.assessment.final_risk_level == "medium"


def test_the_watch_ends_on_its_own(client, setup, auth):
    _, doctor, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=30)
    client.post(f"/api/alerts/{live_alert(pregnancy).id}/resolve/", **auth(doctor.email))
    pregnancy.refresh_from_db()
    pregnancy.watch_until = timezone.now() - timedelta(minutes=1)
    pregnancy.save(update_fields=["watch_until"])

    reading(pregnancy, {**NORMAL, "heart_rate": 110}, minutes_ago=1)

    alert = live_alert(pregnancy)
    assert alert.level == "medium"
    assert alert.raised_during_watch is False


def test_the_pregnancy_shows_its_watch(client, setup, auth):
    hospital, doctor, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=30)
    client.post(f"/api/alerts/{live_alert(pregnancy).id}/resolve/", **auth(doctor.email))

    body = client.get(
        f"/api/patients/{pregnancy.patient_id}/pregnancies/{pregnancy.id}/", **auth(hospital.admin.email)
    ).json()
    assert body["on_watch"] is True
    assert body["watch_until"]


def test_alert_detail_exposes_source_and_event_reading(client, setup, auth):
    hospital, _, _, pregnancy = setup()
    first = reading(pregnancy, NET_HIGH, minutes_ago=5)
    alert = live_alert(pregnancy)

    body = client.get(f"/api/alerts/{alert.id}/", **auth(hospital.admin.email)).json()

    assert body["source"] == "vitals"
    raised = next(e for e in body["events"] if e["kind"] == "raised")
    assert raised["reading"] == str(first.id)
    assert "SpO2" in raised["rule"]
    assert json.dumps(body)  # serialisable end to end
