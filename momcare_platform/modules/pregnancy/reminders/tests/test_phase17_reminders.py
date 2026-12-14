"""Clinical reminders (Phase 17, design C5): windows and applicability, what a
clinician records, the rule that a reminder never prescribes or orders, the
append-only history, the care activities (their SQL agrees with ``state_of``),
tasks from a reminder, the feature switch and tenancy."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.adherence.models import MedicationSchedule
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.care_plans.models import CarePlanMedication
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask
from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview
from momcare_platform.modules.pregnancy.reminders import catalogue, services
from momcare_platform.modules.pregnancy.reminders.models import ClinicalReminderAction
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def at_weeks(pregnancy, weeks: int, days: int = 0) -> None:
    today = timezone.localdate()
    Pregnancy.objects.filter(pk=pregnancy.pk).update(edd=today + timedelta(days=280 - weeks * 7 - days), lmp=None)
    pregnancy.refresh_from_db()


def reminders_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/reminders/"


def action_url(pregnancy, code: str) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/reminders/{code}/actions/"


def states(client, pregnancy, headers) -> dict[str, str]:
    response = client.get(reminders_url(pregnancy), **headers)
    assert response.status_code == 200, response.content
    return {r["code"]: r["state"] for r in response.json()["reminders"]}


def answer_history(pregnancy, **answers) -> None:
    Pregnancy.objects.filter(pk=pregnancy.pk).update(**answers)
    pregnancy.refresh_from_db()


ALL_HIGH_RISK_NO = dict.fromkeys(catalogue.ASPIRIN_HIGH_RISK_FIELDS, Pregnancy.NO)


# ── Windows and applicability ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("weeks", "days", "gdm", "aspirin"),
    [
        (11, 6, "not_yet", "not_yet"),
        (12, 0, "not_yet", "due"),
        (19, 6, "not_yet", "due"),
        (20, 0, "not_yet", "missed"),
        (23, 6, "not_yet", "missed"),
        (24, 0, "due", "missed"),
        (28, 6, "due", "missed"),
        (29, 0, "overdue", "missed"),
    ],
)
def test_windows_on_every_boundary(client, clinic, weeks, days, gdm, aspirin):
    at_weeks(clinic.pregnancy, weeks, days)
    got = states(client, clinic.pregnancy, clinic.provider_auth)
    # Phase 18 added the depression screen (due from booking) and the derived
    # postnatal-contact row (not yet: no birth) to the same list.
    assert got == {
        "gdm_screen": gdm,
        "aspirin_review": aspirin,
        "td_vaccination": "due",
        "ifa_counselling": "due",
        "epds_screen": "due",
        "pnc_contact_due": "not_yet",
    }


def test_applicability_follows_her_recorded_history(client, clinic):
    at_weeks(clinic.pregnancy, 16)
    # Never answered: unknown is not "no" -- the review is due, naming what is unanswered.
    body = client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).json()
    aspirin = next(r for r in body["reminders"] if r["code"] == "aspirin_review")
    assert aspirin["state"] == "due"
    assert len(aspirin["context"]["unanswered_factors"]) == 6 and aspirin["context"]["high_risk_factors"] == []
    # All six answered no: not applicable.
    answer_history(clinic.pregnancy, **ALL_HIGH_RISK_NO)
    assert states(client, clinic.pregnancy, clinic.provider_auth)["aspirin_review"] == "not_applicable"
    # One yes: due, and named.
    answer_history(clinic.pregnancy, chronic_hypertension=Pregnancy.YES)
    body = client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).json()
    aspirin = next(r for r in body["reminders"] if r["code"] == "aspirin_review")
    assert aspirin["state"] == "due"
    assert [f["field"] for f in aspirin["context"]["high_risk_factors"]] == ["chronic_hypertension"]
    # Diabetes before pregnancy: no GDM screen.
    at_weeks(clinic.pregnancy, 25)
    answer_history(clinic.pregnancy, diabetes=Pregnancy.YES)
    assert states(client, clinic.pregnancy, clinic.provider_auth)["gdm_screen"] == "not_applicable"


def test_no_edd_leaves_windowed_reminders_unknown(client, clinic):
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(edd=None, lmp=None)
    got = states(client, clinic.pregnancy, clinic.provider_auth)
    assert got["gdm_screen"] == "unknown" and got["aspirin_review"] == "unknown"
    assert got["td_vaccination"] == "due"


def test_gdm_context_shows_glucose_as_possible_evidence_only(client, clinic):
    at_weeks(clinic.pregnancy, 25)
    VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(hours=1),
        blood_glucose=165,
        glucose_context="fasting",
    )
    body = client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).json()
    gdm = next(r for r in body["reminders"] if r["code"] == "gdm_screen")
    # A high fasting value is shown as possible evidence, never acted on.
    assert [r["blood_glucose_mg_dl"] for r in gdm["context"]["glucose_readings"]] == [165]
    assert "never marks" in gdm["context"]["note"]
    assert gdm["state"] == "due"
    assert gdm["window"]["from"] == "24+0" and gdm["window"]["until"] == "28+6"
    assert set(gdm["sources"]) <= set(body["sources"]) and body["never_prescribes"] is True


# ── Recording what was done ──────────────────────────────────────────────────


def test_only_a_clinician_action_closes_a_reminder_and_deferral_reopens_it(client, clinic):
    at_weeks(clinic.pregnancy, 26)
    done = post(client, action_url(clinic.pregnancy, "gdm_screen"), clinic.provider_auth, {"action": "done"})
    assert done.status_code == 201, done.content
    assert done.json()["state"] == "done" and done.json()["current_action"]["done_on"] == str(timezone.localdate())
    deferred = post(
        client,
        action_url(clinic.pregnancy, "ifa_counselling"),
        clinic.nurse_auth,
        {"action": "deferred", "deferred_until": str(timezone.localdate() + timedelta(days=3)), "note": "Next visit."},
    )
    assert deferred.status_code == 201 and deferred.json()["state"] == "deferred"
    with travel(days=4):
        assert states(client, clinic.pregnancy, clinic.provider_auth)["ifa_counselling"] == "due"
    # History is kept, newest first.
    history = post(
        client,
        action_url(clinic.pregnancy, "ifa_counselling"),
        clinic.provider_auth,
        {"action": "not_indicated", "note": "Already on iron from her own doctor."},
    ).json()["history"]
    assert [h["action"] for h in history] == ["not_indicated", "deferred"]


class travel:
    """Move "today" forward for the reminder rule (the rule reads the date the
    view passes it)."""

    def __init__(self, *, days: int):
        self.days = days

    def __enter__(self):
        from unittest.mock import patch  # noqa: PLC0415

        from momcare_platform.modules.pregnancy import shared  # noqa: PLC0415

        days = self.days
        real = shared.local_today
        # The views take her hospital's date (review batch 23/25), not the server's.
        self._patch = patch(
            "momcare_platform.modules.pregnancy.reminders.api.views.local_today",
            side_effect=lambda pregnancy: real(pregnancy) + timedelta(days=days),
        )
        self._patch.start()

    def __exit__(self, *exc):
        self._patch.stop()


def test_tetanus_doses_with_the_next_date_the_clinician_entered(client, clinic):
    today = timezone.localdate()
    first = post(
        client,
        action_url(clinic.pregnancy, "td_vaccination"),
        clinic.nurse_auth,
        {"action": "done", "dose_number": 1, "next_due_on": str(today + timedelta(days=28))},
    )
    assert first.status_code == 201, first.content
    assert first.json()["state"] == "next_dose_scheduled"
    assert first.json()["context"]["doses"] == [
        {"dose_number": 1, "done_on": str(today), "next_due_on": str(today + timedelta(days=28))}
    ]
    with travel(days=28):
        assert states(client, clinic.pregnancy, clinic.provider_auth)["td_vaccination"] == "due"
    second = post(
        client, action_url(clinic.pregnancy, "td_vaccination"), clinic.nurse_auth, {"action": "done", "dose_number": 2}
    )
    assert second.json()["state"] == "done"


@pytest.mark.parametrize(
    ("code", "body", "field"),
    [
        ("gdm_screen", {"action": "done", "done_on": "2099-01-01"}, "done_on"),
        ("gdm_screen", {"action": "deferred"}, "deferred_until"),
        ("gdm_screen", {"action": "deferred", "deferred_until": "2000-01-01"}, "deferred_until"),
        ("gdm_screen", {"action": "declined", "deferred_until": "2099-01-01"}, "deferred_until"),
        ("gdm_screen", {"action": "done", "dose_number": 1}, "dose_number"),
        ("td_vaccination", {"action": "done"}, "dose_number"),
        ("td_vaccination", {"action": "done", "dose_number": 6}, "dose_number"),
        ("td_vaccination", {"action": "done", "dose_number": 1, "next_due_on": "2000-01-01"}, "next_due_on"),
        ("ifa_counselling", {"action": "not_indicated"}, "note"),
        ("ifa_counselling", {"action": "prescribed"}, "action"),
        ("aspirin_review", {"action": "done", "lab_result": "00000000-0000-0000-0000-000000000000"}, "lab_result"),
        ("aspirin_review", {"action": "done", "medicine": "aspirin 75 mg"}, "medicine"),
        ("gdm_screen", {"action": "done", "done_on": "2020-01-01"}, "done_on"),
    ],
)
def test_bad_actions_are_refused_and_save_nothing(client, clinic, code, body, field):
    response = post(client, action_url(clinic.pregnancy, code), clinic.provider_auth, body)
    assert response.status_code == 400, response.content
    assert field in response.json()
    assert not ClinicalReminderAction.objects.exists()


def _glucose_result(org, patient, pregnancy, by, analyte="fasting_glucose"):
    document = MediaAsset.objects.create(
        organization=org,
        location=patient.location,
        patient=patient,
        uploaded_by=by,
        category=MediaAsset.CATEGORY_LAB_REPORT,
        purpose=MediaAsset.PURPOSE_RECORD,
        file=ContentFile(b"\x89PNG fake", name="lab.png"),
        mime_type="image/png",
        size_bytes=9,
        sha256="0" * 64,
        attached_at=timezone.now(),
    )
    review = LabReview.objects.create(
        organization=org,
        patient=patient,
        pregnancy=pregnancy,
        document=document,
        source=LabReview.SOURCE_STAFF,
        uploaded_by=by,
        status=LabReview.STATUS_VERIFIED,
        reviewed_by=by,
        reviewed_at=timezone.now(),
    )
    return LabResult.objects.create(
        organization=org,
        patient=patient,
        pregnancy=pregnancy,
        lab_review=review,
        source_document=document,
        analyte=analyte,
        value=88,
        unit="mg/dL",
        collected_on=timezone.localdate(),
        glucose_context="fasting",
        verified_by=by,
        verified_at=timezone.now(),
    )


def test_a_gdm_screen_can_name_her_glucose_result_as_evidence(client, clinic):
    at_weeks(clinic.pregnancy, 26)
    mine = _glucose_result(clinic.a.org, clinic.patient, clinic.pregnancy, clinic.provider)
    hb = _glucose_result(clinic.a.org, clinic.patient, clinic.pregnancy, clinic.provider, analyte="hemoglobin")
    other = clinic.other_patient.current_pregnancy
    theirs = _glucose_result(clinic.b.org, clinic.other_patient, other, clinic.other_provider)
    neighbours = _glucose_result(
        clinic.a.org, clinic.neighbour, clinic.neighbour.current_pregnancy, clinic.provider
    )  # another woman at the same hospital
    url = action_url(clinic.pregnancy, "gdm_screen")
    for wrong in (hb, theirs, neighbours):
        refused = post(client, url, clinic.provider_auth, {"action": "done", "lab_result": str(wrong.pk)})
        assert refused.status_code == 400 and refused.json()["code"] == "lab_result_not_found"
    accepted = post(client, url, clinic.provider_auth, {"action": "done", "lab_result": str(mine.pk)})
    assert accepted.status_code == 201, accepted.content
    assert accepted.json()["current_action"]["lab_result_id"] == str(mine.pk)
    body = client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).json()
    gdm = next(r for r in body["reminders"] if r["code"] == "gdm_screen")
    assert [lab["id"] for lab in gdm["context"]["glucose_lab_results"]] == [str(mine.pk)]


def test_no_reminder_ever_creates_a_medicine_an_order_an_alert_or_a_task(client, clinic):
    """Design C5 / section 7: reminders never prescribe, order or close
    themselves. Every action on every reminder writes exactly one action row."""
    at_weeks(clinic.pregnancy, 15)
    answer_history(clinic.pregnancy, previous_preeclampsia=Pregnancy.YES)
    before = (
        CarePlanMedication.objects.count(),
        MedicationSchedule.objects.count(),
        ClinicalTask.objects.count(),
        Alert.objects.count(),
    )
    bodies = {
        "aspirin_review": {"action": "done", "note": "Aspirin started by the provider."},
        "ifa_counselling": {"action": "done"},
        "td_vaccination": {"action": "done", "dose_number": 1},
        "gdm_screen": {"action": "deferred", "deferred_until": str(timezone.localdate() + timedelta(weeks=10))},
    }
    for code, body in bodies.items():
        assert post(client, action_url(clinic.pregnancy, code), clinic.provider_auth, body).status_code == 201
    assert ClinicalReminderAction.objects.count() == len(bodies)
    after = (
        CarePlanMedication.objects.count(),
        MedicationSchedule.objects.count(),
        ClinicalTask.objects.count(),
        Alert.objects.count(),
    )
    assert after == before


# ── Who may, and tenancy ─────────────────────────────────────────────────────


def test_staff_read_clinicians_act_others_refused(client, clinic):
    assert client.get(reminders_url(clinic.pregnancy), **clinic.admin_auth).status_code == 200
    assert (
        post(
            client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.admin_auth, {"action": "done"}
        ).status_code
        == 403
    )
    assert client.get(reminders_url(clinic.pregnancy), **clinic.mother_auth).status_code == 403
    assert client.get(reminders_url(clinic.pregnancy), **clinic.other_auth).status_code == 404
    other = post(
        client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.other_provider_auth, {"action": "done"}
    )
    assert other.status_code == 404
    assert (
        post(client, action_url(clinic.pregnancy, "kick_count"), clinic.provider_auth, {"action": "done"}).status_code
        == 404
    )
    assert not ClinicalReminderAction.objects.exists()


def test_an_ended_pregnancy_takes_no_action(client, clinic):
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(
        status=Pregnancy.STATUS_DELIVERED, outcome_date=timezone.localdate()
    )
    response = post(client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.provider_auth, {"action": "done"})
    assert response.status_code == 409 and response.json()["code"] == "pregnancy_not_active"
    assert set(states(client, clinic.pregnancy, clinic.provider_auth).values()) == {"not_applicable"}


def test_the_history_is_append_only_in_the_database_except_a_transfer_move(client, clinic):
    post(client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.provider_auth, {"action": "done"})
    row = ClinicalReminderAction.objects.get()
    for statement in (
        "UPDATE reminders_clinicalreminderaction SET note = 'rewritten'",
        "UPDATE reminders_clinicalreminderaction SET action = 'declined'",
        "DELETE FROM reminders_clinicalreminderaction",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)
    # The one change a transfer makes: the tenant column.
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE reminders_clinicalreminderaction SET organization_id = %s WHERE id = %s",
            [str(clinic.b.org.pk), str(row.pk)],
        )
    row.refresh_from_db()
    assert row.organization_id == clinic.b.org.pk and row.note == ""


# ── Care activities: SQL agrees with state_of ───────────────────────────────


def _ga_edges() -> list[int | None]:
    days: set[int | None] = {None}
    for spec in catalogue.REMINDERS:
        for edge in (spec.window_from_days, spec.window_until_days):
            if edge is not None:
                days |= {edge - 1, edge, edge + 1}
    return sorted(days, key=lambda d: -1 if d is None else d)


def test_the_care_activity_sql_agrees_with_the_reminder_rule(clinic):
    """Every reminder x window edge x latest action x history. The append-only
    trigger is switched off for this test's own transaction only (rolled back
    at its end) so one pregnancy can be re-used for every case."""
    pregnancy = clinic.pregnancy
    today = timezone.localdate()
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE reminders_clinicalreminderaction DISABLE TRIGGER append_only")
    actions = [
        None,
        {"action": "done", "done_on": today},
        {"action": "not_indicated"},
        {"action": "declined"},
        {"action": "deferred", "deferred_until": today + timedelta(days=1)},
        {"action": "deferred", "deferred_until": today},
        {"action": "done", "done_on": today, "dose_number": 1, "next_due_on": today + timedelta(days=1)},
        {"action": "done", "done_on": today - timedelta(days=30), "dose_number": 1, "next_due_on": today},
    ]
    histories = [{}, {"diabetes": Pregnancy.YES}, ALL_HIGH_RISK_NO, {"multiple_pregnancy": Pregnancy.YES}]
    checked = 0
    base = Pregnancy.objects.filter(pk=pregnancy.pk)
    for spec in catalogue.REMINDERS:
        for ga in _ga_edges():
            for action in actions:
                if action and action.get("dose_number") and not spec.allows_dose:
                    continue
                for history in histories:
                    ClinicalReminderAction.objects.all().delete()
                    edd = None if ga is None else today + timedelta(days=280 - ga)
                    reset = dict.fromkeys(catalogue.ASPIRIN_HIGH_RISK_FIELDS, Pregnancy.UNKNOWN)
                    Pregnancy.objects.filter(pk=pregnancy.pk).update(edd=edd, lmp=None, **(reset | history))
                    pregnancy.refresh_from_db()
                    latest = None
                    if action:
                        latest = ClinicalReminderAction.objects.create(
                            organization_id=pregnancy.patient.organization_id,
                            patient_id=pregnancy.patient_id,
                            pregnancy=pregnancy,
                            code=spec.code,
                            recorded_by=clinic.provider,
                            **action,
                        )
                    state, _reason = services.state_of(spec, pregnancy, latest, today)
                    sql = services.pregnancies_with_due_reminder(base, spec, today=today).exists()
                    assert (state in spec.care_activity_states) == sql, (spec.code, ga, action, history, state)
                    checked += 1
    assert checked > 500


def test_care_activities_and_dashboard_counts(client, clinic):
    at_weeks(clinic.pregnancy, 25)
    at_weeks(clinic.neighbour.current_pregnancy, 10)
    listed = client.get("/api/patients/", {"care_activity": "gdm_screen_due"}, **clinic.provider_auth).json()
    assert [row["id"] for row in listed["results"]] == [str(clinic.patient.pk)]
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()["care_activities"]
    assert kpis["gdm_screen_due"] == 1
    # Both are due for Td and IFA counselling (nothing recorded yet).
    assert kpis["td_due"] == 2 and kpis["ifa_review_due"] == 2
    post(client, action_url(clinic.pregnancy, "gdm_screen"), clinic.provider_auth, {"action": "declined"})
    post(
        client,
        action_url(clinic.pregnancy, "td_vaccination"),
        clinic.provider_auth,
        {"action": "done", "dose_number": 2},
    )
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()["care_activities"]
    assert kpis["gdm_screen_due"] == 0 and kpis["td_due"] == 1


def test_switched_off_reminders_are_refused_and_their_counts_absent(client, clinic):
    ModuleRegistry.objects.create(
        organization=clinic.a.org, module_key="clinical_reminders", display_name="x", is_active=False
    )
    assert client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).status_code == 403
    assert (
        post(
            client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.provider_auth, {"action": "done"}
        ).status_code
        == 403
    )
    refused = client.get("/api/patients/", {"care_activity": "td_due"}, **clinic.provider_auth)
    assert refused.status_code == 403 and refused.json()["feature"] == "clinical_reminders"
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()["care_activities"]
    assert all(kpis[name] is None for name in ("gdm_screen_due", "aspirin_review_due", "td_due", "ifa_review_due"))
    assert client.get("/api/patients/dashboard-kpis/", **clinic.other_auth).json()["care_activities"]["td_due"] == 1


def test_reminder_list_costs_a_fixed_number_of_queries(client, clinic):
    at_weeks(clinic.pregnancy, 25)

    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    post(client, action_url(clinic.pregnancy, "gdm_screen"), clinic.provider_auth, {"action": "declined"})
    count()
    before = count()
    for n in range(3):
        post(
            client,
            action_url(clinic.pregnancy, "td_vaccination"),
            clinic.provider_auth,
            {"action": "done", "dose_number": n + 1},
        )
        post(client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.nurse_auth, {"action": "done"})
    assert count() == before


# ── A task from a reminder ───────────────────────────────────────────────────


def test_a_reminder_becomes_one_open_task(client, clinic):
    at_weeks(clinic.pregnancy, 26)
    # The task inbox's branch reach: a clinician files tasks for the branches
    # they cover (every real clinician has at least one).
    clinic.provider.locations.add(clinic.patient.location)
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/gdm_screen/task/"
    response = post(client, url, clinic.provider_auth, {"assigned_to": str(clinic.nurse.staff.pk), "priority": "soon"})
    assert response.status_code == 201, response.content
    task = response.json()
    assert task["source"] == "reminder" and task["source_code"] == "gdm_screen"
    assert task["patient"]["id"] == str(clinic.patient.pk) and task["assigned_to"]["staff_id"] == str(
        clinic.nurse.staff.pk
    )
    again = post(client, url, clinic.provider_auth, {})
    assert again.status_code == 409 and again.json()["code"] == "task_exists"
    body = client.get(reminders_url(clinic.pregnancy), **clinic.provider_auth).json()
    gdm = next(r for r in body["reminders"] if r["code"] == "gdm_screen")
    assert gdm["open_task"]["id"] == task["id"]
    # The task is a work item: the reminder stays due until a clinician records an action.
    assert gdm["state"] == "due"
    assert post(client, url, clinic.other_provider_auth, {}).status_code == 404
    ModuleRegistry.objects.create(
        organization=clinic.a.org, module_key="clinical_tasks", display_name="x", is_active=False
    )
    other_code = f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/ifa_counselling/task/"
    assert post(client, other_code, clinic.provider_auth, {}).status_code == 403


def test_another_mother_at_the_same_hospital_is_unaffected(client, clinic):
    mother = enrolled_mother(clinic.a.org, "third@clinic.test", first_name="Zoya")
    mother.refresh_from_db()
    post(client, action_url(clinic.pregnancy, "ifa_counselling"), clinic.provider_auth, {"action": "done"})
    assert states(client, mother.current_pregnancy, clinic.provider_auth)["ifa_counselling"] == "due"


def test_a_reminder_task_keeps_the_task_inbox_branch_reach(client, clinic):
    """POST /api/tasks/ refuses a branch the clinician does not cover; the
    reminder's own task route filed into it anyway (12 Dec 2026)."""
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask  # noqa: PLC0415

    at_weeks(clinic.pregnancy, 26)
    elsewhere = Location.objects.create(organization=clinic.a.org, name="Another Branch")
    clinic.patient.location = elsewhere
    clinic.patient.save(update_fields=["location", "updated_at"])

    url = f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/gdm_screen/task/"
    response = post(client, url, clinic.provider_auth, {})
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "location_required"
    assert not ClinicalTask.objects.filter(location=elsewhere).exists()
