"""Medicine schedules, dose confirmation, the 3-missed-days flag and exercise
logs (Phase 8, MC-025/027/028)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.adherence import services
from momcare_platform.modules.pregnancy.adherence.models import (
    ExerciseLog,
    MedicationDose,
    MedicationMissedFlag,
    MedicationSchedule,
)
from momcare_platform.modules.pregnancy.care_plans.models import (
    CarePlan,
    CarePlanMedication,
    CarePlanSectionVersion,
)
from momcare_platform.modules.pregnancy.shared import local_today


def make_plan(pregnancy, today):
    return CarePlan.objects.create(
        pregnancy=pregnancy,
        month_number=5,
        period_start=today - timedelta(days=10),
        period_end=today + timedelta(days=19),
    )


@pytest.fixture
def plan(clinic):
    today = local_today(clinic.pregnancy)
    plan = make_plan(clinic.pregnancy, today)
    CarePlanSectionVersion.objects.create(
        care_plan=plan,
        section="exercise",
        content={
            "activities": [
                {"item_key": "walking", "text": "Walk for 20 minutes", "duration_minutes": 20},
                {"item_key": "pelvic_floor", "text": "Pelvic floor exercises", "frequency_per_week": 7},
            ],
            "avoid": [],
        },
        state_key="k",
    )
    return plan


@pytest.fixture
def medication(clinic, plan):
    return CarePlanMedication.objects.create(
        care_plan=plan, text="Iron 60 mg + folic acid 400 mcg, once daily", added_by=clinic.provider
    )


def schedule_url(medication):
    return f"/api/care-plans/{medication.care_plan_id}/medications/{medication.pk}/schedule/"


def put(client, url, auth, body):
    return client.put(url, data=body, content_type="application/json", **auth)


def test_a_provider_schedules_a_medicine_and_only_a_provider_may(client, clinic, medication):
    url = schedule_url(medication)
    assert put(client, url, clinic.nurse_auth, {"times": ["08:00"]}).status_code == 403
    assert put(client, url, clinic.admin_auth, {"times": ["08:00"]}).status_code == 403
    created = put(client, url, clinic.provider_auth, {"times": ["20:00", "08:00"]})
    assert created.status_code == 201, created.content
    assert created.json()["times"] == ["08:00", "20:00"]
    assert created.json()["start_date"] == str(local_today(clinic.pregnancy))
    assert put(client, url, clinic.provider_auth, {"times": ["09:00"]}).status_code == 200
    assert client.get(url, **clinic.nurse_auth).json()["times"] == ["09:00"]
    # Another hospital: 404, never 403.
    assert client.get(url, **clinic.other_auth).status_code == 404
    assert put(client, url, clinic.other_provider_auth, {"times": ["08:00"]}).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"times": []},
        {"times": ["8am"]},
        {"times": ["24:00"]},
        {"times": ["08:00", "08:00"]},
        {"times": ["08:00"], "start_date": "2020-01-01"},
        {"times": ["08:00"], "start_date": "2030-01-10", "end_date": "2030-01-01"},
        {"times": ["01:00", "02:00", "03:00", "04:00", "05:00", "06:00", "07:00"]},
    ],
)
def test_schedule_validation(client, clinic, medication, body):
    assert put(client, schedule_url(medication), clinic.provider_auth, body).status_code == 400


def test_she_sees_todays_doses_and_confirms_them(client, clinic, medication):
    put(client, schedule_url(medication), clinic.provider_auth, {"times": ["08:00", "20:00"]})
    body = client.get("/api/my-medicines/doses/", **clinic.mother_auth).json()
    assert [d["slot"] for d in body["doses"]] == ["08:00", "20:00"]
    assert all(d["status"] == "pending" for d in body["doses"])
    dose_id = body["doses"][0]["id"]
    confirm = client.post(
        f"/api/my-medicines/doses/{dose_id}/confirm/",
        data={"status": "taken"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert confirm.status_code == 200 and confirm.json()["status"] == "taken"
    # Another woman, even at the same hospital, cannot touch it.
    other = client.post(
        f"/api/my-medicines/doses/{dose_id}/confirm/",
        data={"status": "skipped"},
        content_type="application/json",
        **clinic.neighbour_auth,
    )
    assert other.status_code == 404
    bad = client.post(
        f"/api/my-medicines/doses/{dose_id}/confirm/",
        data={"status": "maybe"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert bad.status_code == 400
    assert client.get("/api/my-medicines/doses/?date=2020-01-01", **clinic.mother_auth).status_code == 400


def test_an_old_dose_cannot_be_confirmed(client, clinic, medication):
    today = local_today(clinic.pregnancy)
    schedule = services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=5), end_date=None, by=clinic.provider
    )
    old = MedicationDose.objects.create(
        organization=clinic.a.org,
        schedule=schedule,
        pregnancy=clinic.pregnancy,
        scheduled_date=today - timedelta(days=3),
        slot="08:00",
    )
    response = client.post(
        f"/api/my-medicines/doses/{old.pk}/confirm/",
        data={"status": "taken"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert response.status_code == 409


def test_three_missed_days_flag_notify_and_show_as_a_care_activity(client, clinic, medication):
    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=3), end_date=None, by=clinic.provider
    )
    # Two missed days (and one before the medicine started) are not a streak.
    assert services.evaluate_missed(clinic.pregnancy, today=today - timedelta(days=1)) is None
    flag = services.evaluate_missed(clinic.pregnancy, today=today)
    assert flag is not None and flag.first_missed_day == today - timedelta(days=3)
    # Idempotent: one flag, one notice each.
    assert services.evaluate_missed(clinic.pregnancy, today=today) is None
    assert Notification.objects.filter(recipient=clinic.provider, notification_type="medication_missed").count() == 1
    assert (
        Notification.objects.filter(recipient=clinic.patient.user, notification_type="medication_reminder").count()
        == 1
    )

    listed = client.get("/api/patients/?care_activity=medication_missed", **clinic.nurse_auth).json()
    assert [p["id"] for p in listed["results"]] == [str(clinic.patient.pk)]
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.nurse_auth).json()
    assert kpis["care_activities"]["medication_missed"] == 1
    # Another hospital never sees her in its list.
    assert client.get("/api/patients/?care_activity=medication_missed", **clinic.other_auth).json()["count"] == 0

    # Taking today's dose clears the flag.
    dose = client.get("/api/my-medicines/doses/", **clinic.mother_auth).json()["doses"][0]
    client.post(
        f"/api/my-medicines/doses/{dose['id']}/confirm/",
        data={"status": "taken"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert not MedicationMissedFlag.objects.filter(cleared_at__isnull=True).exists()
    assert client.get("/api/patients/?care_activity=medication_missed", **clinic.nurse_auth).json()["count"] == 0


def test_a_skipped_dose_does_not_clear_the_flag(clinic, medication):
    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=3), end_date=None, by=clinic.provider
    )
    services.evaluate_missed(clinic.pregnancy, today=today)
    dose = services.doses_for(clinic.pregnancy, today, today).first()
    services.confirm_dose(dose, status="skipped", by=clinic.patient.user)
    assert MedicationMissedFlag.objects.filter(cleared_at__isnull=True).count() == 1


def test_the_sweep_flags_across_hospitals(clinic, medication):
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=3), end_date=None, by=clinic.provider
    )
    with bypass_rls():
        assert services.sweep_missed() == 1
        assert services.sweep_missed() == 0


def test_compliance_timeline_colours_each_day(client, clinic, medication):
    today = local_today(clinic.pregnancy)
    schedule = services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=2), end_date=None, by=clinic.provider
    )
    services.ensure_doses(clinic.pregnancy, today - timedelta(days=2), today)
    MedicationDose.objects.filter(schedule=schedule, scheduled_date=today - timedelta(days=1)).update(status="taken")
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/medication-adherence/?from={today - timedelta(days=2)}&to={today}"
    body = client.get(url, **clinic.nurse_auth).json()
    assert [d["summary"] for d in body["days"]] == ["missed", "taken", "pending"]
    assert body["counts"] == {"taken": 1, "skipped": 0, "missed": 1, "pending": 1}
    assert body["adherence_pct"] == 50.0
    assert body["schedules"][0]["times"] == ["08:00"]
    assert client.get(url, **clinic.other_auth).status_code == 404
    assert client.get(url, **clinic.mother_auth).status_code == 403
    too_long = f"/api/pregnancies/{clinic.pregnancy.pk}/medication-adherence/?from=2026-01-01&to=2026-12-01"
    assert client.get(too_long, **clinic.nurse_auth).status_code == 400


def test_stopping_a_schedule_keeps_confirmed_doses_and_drops_future_placeholders(client, clinic, medication):
    url = schedule_url(medication)
    put(client, url, clinic.provider_auth, {"times": ["08:00", "20:00"]})
    doses = client.get("/api/my-medicines/doses/", **clinic.mother_auth).json()["doses"]
    client.post(
        f"/api/my-medicines/doses/{doses[0]['id']}/confirm/",
        data={"status": "taken"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert client.delete(url, **clinic.provider_auth).status_code == 204
    assert MedicationSchedule.objects.get(medication=medication).is_active is False
    assert list(MedicationDose.objects.values_list("status", flat=True)) == ["taken"]
    assert client.get("/api/my-medicines/doses/", **clinic.mother_auth).json()["doses"] == []


def test_she_logs_exercise_from_her_plan_and_staff_see_it(client, clinic, plan):
    body = client.get("/api/my-exercise/", **clinic.mother_auth).json()
    assert [i["item_key"] for i in body["items"]] == ["walking", "pelvic_floor"]
    assert not any(i["done"] for i in body["items"])
    logged = client.post(
        "/api/my-exercise/log/", data={"item_key": "walking"}, content_type="application/json", **clinic.mother_auth
    )
    assert logged.status_code == 200 and logged.json()["done"] is True
    # Toggling the same day updates the one row.
    client.post(
        "/api/my-exercise/log/",
        data={"item_key": "walking", "done": False},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert ExerciseLog.objects.count() == 1
    client.post(
        "/api/my-exercise/log/", data={"item_key": "walking"}, content_type="application/json", **clinic.mother_auth
    )
    assert client.get("/api/my-exercise/", **clinic.mother_auth).json()["items"][0]["done"] is True
    bad = client.post(
        "/api/my-exercise/log/", data={"item_key": "skydiving"}, content_type="application/json", **clinic.mother_auth
    )
    assert bad.status_code == 400
    old = client.post(
        "/api/my-exercise/log/",
        data={"item_key": "walking", "date": "2020-01-01"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert old.status_code == 400

    url = f"/api/pregnancies/{clinic.pregnancy.pk}/exercise-logs/"
    staff = client.get(url, **clinic.nurse_auth).json()
    assert staff["days_with_exercise"] == 1 and staff["logs"][0]["label"] == "Walk for 20 minutes"
    assert client.get(url, **clinic.other_auth).status_code == 404


def test_removing_a_medicine_stops_its_dose_schedule(client, clinic, medication):
    """Its schedule could no longer be reached once the medicine was removed,
    and kept asking her to take it (12 Dec 2026)."""
    url = schedule_url(medication)
    assert put(client, url, clinic.provider_auth, {"times": ["08:00"]}).status_code == 201
    removed = client.delete(
        f"/api/care-plans/{medication.care_plan_id}/medications/{medication.pk}/",
        data={"reason": "Stopped."},
        content_type="application/json",
        **clinic.provider_auth,
    )
    assert removed.status_code == 200, removed.content
    assert not MedicationSchedule.objects.filter(medication=medication, is_active=True).exists()


def test_only_its_author_edits_a_care_plan_row(client, clinic, medication):
    from momcare_platform.modules.pregnancy.care_plans.models import CarePlanNote  # noqa: PLC0415

    note = CarePlanNote.objects.create(
        care_plan=medication.care_plan, text="Rest after lunch.", added_by=clinic.provider
    )
    url = f"/api/care-plans/{note.care_plan_id}/notes/{note.pk}/"
    body = {"text": "Something the provider never wrote."}
    other = client.patch(url, data=body, content_type="application/json", **clinic.nurse_auth)
    assert other.status_code == 403, other.content
    note.refresh_from_db()
    assert note.text == "Rest after lunch."
    own = client.patch(
        url, data={"text": "Rest after lunch, 30 minutes."}, content_type="application/json", **clinic.provider_auth
    )
    assert own.status_code == 200, own.content
    note.refresh_from_db()
    assert note.text == "Rest after lunch, 30 minutes."
