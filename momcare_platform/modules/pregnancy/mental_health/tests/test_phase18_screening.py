"""EPDS and PHQ-9 screening (Phase 18, design C4, X2).

- scoring is the papers' arithmetic (EPDS items 3 and 5-10 reverse-scored);
- a self-harm answer above zero raises the High ``mental_health`` alert, in
  both modes, and **never emails her family** (fault-injected);
- clinicians only (never the administrator); another hospital 404; her app
  shows her answers and the date, never a score or a label;
- a positive screen sits on ``mental_health_follow_up`` until a clinician
  records a follow-up; the depression-screen reminder runs once per phase;
- append-only, replay-safe, moved on a transfer but not copied.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.core import mail
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.notifications.models import EmailOutbox
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.emergency_contacts import create_contact
from momcare_platform.core.patients.models import CONSENT_FAMILY_ALERTS
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks, record_birth
from momcare_platform.modules.pregnancy.mental_health import instruments
from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening, ScreeningFollowUp

pytestmark = pytest.mark.django_db

# EPDS option indexes (position in the list as served), all items at the
# "best" end: items 1, 2, 4 -> index 0 = 0 points; reverse items -> index 3 = 0.
EPDS_CALM = [0, 0, 3, 0, 3, 3, 3, 3, 3, 3]
PHQ_CALM = [0] * 9


def screenings_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/mental-health-screenings/"


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def epds(**changes) -> list[int]:
    answers = list(EPDS_CALM)
    for number, index in changes.items():
        answers[int(number.strip("q")) - 1] = index
    return answers


# ── Scoring (pure) ───────────────────────────────────────────────────────────


def test_epds_scoring_follows_cox_1987():
    definition = instruments.EPDS_INSTRUMENT
    assert instruments.score(definition, EPDS_CALM) == (0, 0)
    # Worst answer everywhere: items 1, 2, 4 at index 3, reverse items at index 0.
    worst = [3, 3, 0, 3, 0, 0, 0, 0, 0, 0]
    assert instruments.score(definition, worst) == (30, 3)
    assert definition.max_score == 30
    assert instruments.score(definition, epds(q10=2)) == (1, 1)  # "Hardly ever" = 1 point
    assert [o.score for o in definition.items[2].options] == [3, 2, 1, 0]  # item 3 reverse-scored
    assert [o.score for o in definition.items[3].options] == [0, 1, 2, 3]  # item 4 forward


def test_phq9_scoring_and_bands_follow_kroenke_2001():
    definition = instruments.PHQ9_INSTRUMENT
    assert instruments.score(definition, [3] * 9 + [3]) == (27, 3)  # the difficulty item is unscored
    assert definition.max_score == 27
    assert instruments.interpretation(definition, 10, 0)["severity_band"] == "moderate"
    assert instruments.interpretation(definition, 9, 0)["above_threshold"] is False
    assert instruments.interpretation(instruments.EPDS_INSTRUMENT, 13, 0)["above_threshold"] is True
    assert instruments.interpretation(instruments.EPDS_INSTRUMENT, 12, 0)["above_threshold"] is False


@pytest.mark.parametrize(
    "answers", [[], [0] * 9, [0] * 11, [0] * 9 + ["x"], [0] * 9 + [4], [0] * 9 + [True], "0000000000"]
)
def test_bad_answers_are_refused(answers):
    with pytest.raises(instruments.AnswerError):
        instruments.check_answers(instruments.EPDS_INSTRUMENT, answers)


# ── The alert ────────────────────────────────────────────────────────────────


def test_a_self_harm_answer_raises_one_high_alert_in_either_mode(client, clinic):
    calm = post(
        client, "/api/my-mental-health-screenings/", clinic.mother_auth, {"instrument": "epds", "answers": EPDS_CALM}
    )
    assert calm.status_code == 201 and not Alert.objects.exists()
    response = post(
        client, "/api/my-mental-health-screenings/", clinic.mother_auth, {"instrument": "epds", "answers": epds(q10=2)}
    )
    assert response.status_code == 201
    alert = Alert.objects.get(pregnancy=clinic.pregnancy)
    assert alert.source == "mental_health" and alert.level == "high"
    assert "answer" not in alert.reason_text.lower() and "harm" not in alert.reason_text.lower()
    # A clinician's interview with PHQ-9 item 9 above zero sharpens the same live alert.
    post(client, screenings_url(clinic.pregnancy), clinic.nurse_auth, {"instrument": "phq9", "answers": [0] * 8 + [1]})
    assert Alert.objects.filter(pregnancy=clinic.pregnancy, source="mental_health").count() == 1
    # Her alert history words it neutrally.
    mine = client.get("/api/my-alerts/", **clinic.mother_auth).json()
    rows = mine["results"] if isinstance(mine, dict) and "results" in mine else mine
    assert rows[0]["reasons"] == ["Your care team will contact you."]


def test_a_mental_health_alert_never_emails_her_family(client, clinic, settings, django_capture_on_commit_callbacks):
    settings.MOMCARE_ALERT_EMAILS_ENABLED = True
    settings.MOMCARE_TEST_INBOX = ""
    create_contact(
        clinic.patient,
        {"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321", "email": "b@family.test"},
    )
    record_consent(
        purpose=CONSENT_FAMILY_ALERTS, status="granted", patient=clinic.patient, recorded_by=None, recorded_via="staff"
    )
    with django_capture_on_commit_callbacks(execute=True):
        # Item 10, first option: "Yes, quite often" (3 points).
        response = post(
            client,
            "/api/my-mental-health-screenings/",
            clinic.mother_auth,
            {"instrument": "epds", "answers": epds(q10=0)},
        )
        assert response.status_code == 201
    alert = Alert.objects.get(source="mental_health")
    assert alert.level == "high"
    assert not EmailOutbox.objects.filter(audience="family", target_id=alert.pk).exists()
    assert not [m for m in mail.outbox if "b@family.test" in m.to]
    # Control: a High symptom alert for the same woman does email her family.
    with django_capture_on_commit_callbacks(execute=True):
        raise_source_alert(clinic.pregnancy, source="symptom", level="high", reason="Reported danger sign: x")
    assert EmailOutbox.objects.filter(audience="family").exists()
    # The staff email (no name, no answers) says only what to do.
    staff = [m for m in mail.outbox if clinic.provider.email in m.to]
    assert staff and "screening answer needs a clinician's call today" in staff[0].body
    assert "harm" not in staff[0].body.lower()


# ── Who sees what ────────────────────────────────────────────────────────────


def test_clinicians_only_and_another_hospital_gets_404(client, clinic):
    created = post(
        client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "phq9", "answers": PHQ_CALM}
    )
    assert created.status_code == 201, created.content
    detail_url = f"/api/mental-health-screenings/{created.json()['id']}/"
    assert client.get(screenings_url(clinic.pregnancy), **clinic.admin_auth).status_code == 403
    assert client.get(detail_url, **clinic.admin_auth).status_code == 403
    assert client.get(detail_url, **clinic.nurse_auth).status_code == 200
    # Reading her screening leaves an audit row (a PHI path outside /api/pregnancies).
    from momcare_platform.core.organization.models import AuditLog  # noqa: PLC0415

    assert AuditLog.objects.filter(endpoint=detail_url, user=clinic.nurse).exists()
    assert client.get(detail_url, **clinic.other_provider_auth).status_code == 404
    assert client.get(screenings_url(clinic.pregnancy), **clinic.other_provider_auth).status_code == 404
    assert client.get(detail_url, **clinic.mother_auth).status_code == 403
    response = post(client, f"{detail_url}follow-ups/", clinic.other_provider_auth, {"outcome": "contacted"})
    assert response.status_code == 404


def test_the_staff_view_scores_and_interprets_on_read(client, clinic):
    answers = epds(q1=3, q2=3, q4=3, q8=0)  # 3 + 3 + 3 + 3 = 12
    body = post(
        client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "epds", "answers": answers}
    ).json()
    assert body["total_score"] == 12 and body["interpretation"]["above_threshold"] is False
    assert body["mode"] == "interview" and body["phase"] == "antenatal"
    assert body["answers"][0] == {
        "number": 1,
        "question": "I have been able to laugh and see the funny side of things",
        "answer": "Not at all",
        "option_index": 3,
        "score": 3,
    }
    assert "Cox" in body["citation"] and body["needs_follow_up"] is False


def test_her_view_shows_answers_and_date_never_a_score(client, clinic):
    body = post(
        client, "/api/my-mental-health-screenings/", clinic.mother_auth, {"instrument": "epds", "answers": epds(q10=1)}
    ).json()
    assert set(body) == {"id", "instrument", "instrument_name", "completed_at", "answers", "message", "support"}
    text = json.dumps(body)
    assert "score" not in text and "threshold" not in text and "interpretation" not in text
    assert body["support"]["care_team_will_contact_you"] is True and body["support"]["crisis_text"]["ur"]
    assert body["message"]["en"].startswith("Completed on")
    listed = client.get("/api/my-mental-health-screenings/", **clinic.mother_auth).json()
    assert listed["count"] == 1 and "score" not in json.dumps(listed)
    assert client.get("/api/my-mental-health-screenings/", **clinic.neighbour_auth).json()["count"] == 0


def test_languages_and_instruments_are_named_with_their_licence(client, clinic):
    listing = client.get("/api/meta/screening-instruments/", **clinic.mother_auth).json()
    assert {i["code"] for i in listing["instruments"]} == {"epds", "phq9"}
    one = client.get("/api/meta/screening-instruments/epds/", **clinic.mother_auth).json()
    assert len(one["items"]) == 10 and "Royal College of Psychiatrists" in one["notice"] and one["licence"]
    refused = client.get("/api/meta/screening-instruments/epds/", {"language": "ur"}, **clinic.mother_auth)
    assert refused.status_code == 400 and refused.json()["code"] == "language_not_available"
    urdu = post(
        client,
        "/api/my-mental-health-screenings/",
        clinic.mother_auth,
        {"instrument": "phq9", "answers": PHQ_CALM, "language": "ur"},
    )
    assert urdu.status_code == 400 and urdu.json()["code"] == "language_not_available"


# ── Follow-up and the care activity ──────────────────────────────────────────


def test_a_positive_screen_stays_on_follow_up_until_a_clinician_records_one(client, clinic):
    params = {"care_activity": "mental_health_follow_up"}
    positive = post(
        client,
        screenings_url(clinic.pregnancy),
        clinic.provider_auth,
        {"instrument": "phq9", "answers": [2] * 5 + [0] * 4},
    ).json()
    assert positive["total_score"] == 10 and positive["follow_up_pending"] is True
    assert not Alert.objects.exists()  # a total alone raises no alert
    assert client.get("/api/patients/", params, **clinic.provider_auth).json()["count"] == 1
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.provider_auth).json()
    assert kpis["care_activities"]["mental_health_follow_up"] == 1
    # A later, calm screen does not clear an unanswered positive one.
    post(client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "phq9", "answers": PHQ_CALM})
    assert client.get("/api/patients/", params, **clinic.provider_auth).json()["count"] == 1
    url = f"/api/mental-health-screenings/{positive['id']}/follow-ups/"
    assert post(client, url, clinic.provider_auth, {"outcome": "made_up"}).status_code == 400
    followed = post(client, url, clinic.nurse_auth, {"outcome": "referred", "note": "Referred to the psychologist."})
    assert followed.status_code == 201 and followed.json()["follow_ups"][0]["outcome"] == "referred"
    assert client.get("/api/patients/", params, **clinic.provider_auth).json()["count"] == 0


def test_the_depression_screen_reminder_runs_once_per_phase(client, clinic):
    def state() -> str:
        body = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/", **clinic.provider_auth).json()
        return next(r["state"] for r in body["reminders"] if r["code"] == "epds_screen")

    def due_listed() -> int:
        """1 when she is on the care activity (the neighbour is due too)."""
        rows = client.get("/api/patients/", {"care_activity": "epds_screen_due"}, **clinic.provider_auth).json()
        return sum(1 for row in rows["results"] if row["id"] == str(clinic.patient.pk))

    at_weeks(clinic.pregnancy, 30)
    assert state() == "due" and due_listed() == 1
    before_the_birth = (timezone.now() - timedelta(days=20)).isoformat()
    body = {"instrument": "epds", "answers": EPDS_CALM, "completed_at": before_the_birth}
    assert post(client, "/api/my-mental-health-screenings/", clinic.mother_auth, body).status_code == 201
    assert state() == "done" and due_listed() == 0
    # After the birth: a new phase, not yet due until day 14.
    record_birth(client, clinic, hours_ago=24 * 5)
    assert state() == "not_yet" and due_listed() == 0
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord  # noqa: PLC0415

    BirthRecord.objects.update(delivered_at=timezone.now() - timedelta(days=15))
    assert state() == "due" and due_listed() == 1
    # A clinician defers it past her EDD (normal after the birth), then it is done by a screening.
    deferred = post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/epds_screen/actions/",
        clinic.provider_auth,
        {"action": "deferred", "deferred_until": (timezone.localdate() + timedelta(days=60)).isoformat()},
    )
    assert deferred.status_code == 201, deferred.content
    assert state() == "deferred" and due_listed() == 0
    post(client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "epds", "answers": EPDS_CALM})
    assert state() == "done"


def test_the_screen_care_activity_sql_agrees_with_the_rule(client, clinic):
    """The reminder's state and the care activity agree in each phase, with and
    without a screening and a deferral."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reminders import catalogue  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reminders import services as reminders  # noqa: PLC0415

    at_weeks(clinic.pregnancy, 30)
    spec = catalogue.BY_CODE["epds_screen"]
    checked = 0
    for birth_days_ago in (None, 3, 13, 14, 30):
        BirthRecord.objects.filter(pregnancy=clinic.pregnancy).delete()
        if birth_days_ago is not None:
            BirthRecord.objects.create(
                organization=clinic.a.org,
                patient=clinic.patient,
                pregnancy=clinic.pregnancy,
                delivered_at=timezone.now() - timedelta(days=birth_days_ago, hours=1),
                place="home",
                mode="spontaneous_vaginal",
                recorded_by=clinic.provider,
            )
        pregnancy = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
        body = reminders.reminder_payload(
            spec,
            pregnancy,
            list(reminders.actions_by_code(pregnancy, clinic.a.org.pk).get("epds_screen", [])),
            today=timezone.localdate(),
            organization_id=clinic.a.org.pk,
        )
        with bypass_rls():
            sql = reminders.pregnancies_with_due_screen(
                Pregnancy.objects.filter(pk=pregnancy.pk), today=timezone.localdate()
            ).exists()
        assert sql == (body["state"] == "due"), (birth_days_ago, body["state"])
        checked += 1
    assert checked == 5


# ── Records ──────────────────────────────────────────────────────────────────


def test_a_replayed_submission_returns_the_stored_row(client, clinic):
    client_id = str(uuid.uuid4())
    body = {"instrument": "epds", "answers": epds(q10=1), "client_id": client_id}
    first = post(client, "/api/my-mental-health-screenings/", clinic.mother_auth, body)
    second = post(client, "/api/my-mental-health-screenings/", clinic.mother_auth, body)
    assert first.status_code == 201 and second.status_code == 200
    assert first.json()["id"] == second.json()["id"] and MentalHealthScreening.objects.count() == 1


def test_screenings_and_follow_ups_are_append_only_except_a_transfer_move(client, clinic):
    created = post(
        client,
        screenings_url(clinic.pregnancy),
        clinic.provider_auth,
        {"instrument": "epds", "answers": epds(q1=3, q2=3, q4=3, q8=0, q9=0)},
    ).json()
    post(
        client,
        f"/api/mental-health-screenings/{created['id']}/follow-ups/",
        clinic.provider_auth,
        {"outcome": "contacted"},
    )
    for statement in (
        "UPDATE mental_health_mentalhealthscreening SET total_score = 0",
        "DELETE FROM mental_health_mentalhealthscreening",
        "UPDATE mental_health_screeningfollowup SET outcome = 'declined'",
        "DELETE FROM mental_health_screeningfollowup",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE mental_health_mentalhealthscreening SET organization_id = %s", [str(clinic.b.org.pk)])
    assert MentalHealthScreening.objects.get().organization_id == clinic.b.org.pk
    assert ScreeningFollowUp.objects.count() == 1


def test_only_an_open_episode_takes_a_screening(client, clinic):
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415

    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status="delivered", outcome_date=timezone.localdate())
    response = post(
        client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "epds", "answers": EPDS_CALM}
    )
    assert response.status_code == 409 and response.json()["code"] == "pregnancy_not_active"


def test_her_data_export_holds_her_answers_and_dates_only(client, clinic):
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    post(client, "/api/my-mental-health-screenings/", clinic.mother_auth, {"instrument": "phq9", "answers": [1] * 9})
    with bypass_rls():
        sections: dict[str, Any] = dict(build_sections(clinic.patient.user))
    [row] = sections["mental_health_screenings"]
    assert set(row) == {"pregnancy_id", "instrument", "completed_at", "answers"}
    assert row["answers"][0] == {
        "number": 1,
        "question": "Little interest or pleasure in doing things",
        "answer": "Several days",
    }


def test_the_staff_list_costs_a_fixed_number_of_queries(client, clinic):
    def selects() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(screenings_url(clinic.pregnancy), **clinic.provider_auth).status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    first = post(
        client, screenings_url(clinic.pregnancy), clinic.provider_auth, {"instrument": "phq9", "answers": [2] * 9}
    ).json()
    post(
        client,
        f"/api/mental-health-screenings/{first['id']}/follow-ups/",
        clinic.provider_auth,
        {"outcome": "contacted"},
    )
    selects()
    before = selects()
    for _ in range(3):
        created = post(
            client, screenings_url(clinic.pregnancy), clinic.nurse_auth, {"instrument": "phq9", "answers": [2] * 9}
        ).json()
        post(
            client,
            f"/api/mental-health-screenings/{created['id']}/follow-ups/",
            clinic.provider_auth,
            {"outcome": "contacted"},
        )
    assert selects() == before


def test_her_message_dates_the_screening_on_her_own_calendar_day(client, clinic):
    """20:00 UTC is 01:00 the next day in Lahore: the message gave the UTC day."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from momcare_platform.modules.pregnancy.mental_health.api.views import her_payload  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening  # noqa: PLC0415

    post(client, "/api/my-mental-health-screenings/", clinic.mother_auth, {"instrument": "epds", "answers": epds()})
    screening = MentalHealthScreening.objects.select_related("patient__location").get()
    screening.completed_at = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)  # in memory only: the row is append-only
    screening.patient.location.timezone = "Asia/Karachi"

    body = her_payload(screening, clinic.a.org)

    assert "12 Dec 2026" in body["message"]["en"]


def test_her_list_costs_a_fixed_number_of_queries(client, clinic):
    """Her message dates each screening on her local day (her branch's zone):
    the branch must come with the list, not one query per row."""
    url = "/api/my-mental-health-screenings/"

    def selects() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(url, **clinic.mother_auth).status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    post(client, url, clinic.mother_auth, {"instrument": "epds", "answers": epds()})
    selects()
    before = selects()
    for _ in range(3):
        post(client, url, clinic.mother_auth, {"instrument": "epds", "answers": epds()})
    assert selects() == before


def test_a_screening_re_reads_the_episode_before_saving(clinic):
    """A discharge committed after the view's check: raise_source_alert then
    returned None and a self-harm answer was stored with no alert on an ended
    episode. The status is read again under the alert lock: refused, nothing kept."""
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.mental_health import services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening  # noqa: PLC0415

    stale = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    Pregnancy.objects.filter(pk=stale.pk).update(status="delivered", outcome_date=timezone.localdate())

    with pytest.raises(services.ScreeningError):
        services.record_screening(stale, instrument="epds", answers=epds(q10=2), mode="interview", by=clinic.provider)

    assert not MentalHealthScreening.objects.filter(pregnancy_id=stale.pk).exists()


def test_a_hospital_admin_never_reads_who_screened_positive(client, clinic):
    """The care-activity list named the women with a positive screen, and the
    KPI gave the exact count, to a hospital_admin (12 Dec 2026): clinicians only,
    like the screenings."""
    post(
        client,
        screenings_url(clinic.pregnancy),
        clinic.provider_auth,
        {"instrument": "phq9", "answers": [2] * 5 + [0] * 4},
    )
    params = {"care_activity": "mental_health_follow_up"}
    assert client.get("/api/patients/", params, **clinic.admin_auth).status_code == 403
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()
    assert kpis["care_activities"]["mental_health_follow_up"] is None
    assert client.get("/api/patients/", params, **clinic.provider_auth).json()["count"] == 1


def test_her_app_reads_the_questions_without_scores_or_the_cut_off(client, clinic):
    """Design C4: she never sees a score, threshold or label; the questionnaire
    endpoint gave her every option's score and the threshold (12 Dec 2026)."""
    hers = client.get("/api/meta/screening-instruments/epds/", **clinic.mother_auth).json()
    assert {"threshold", "threshold_note", "max_score"}.isdisjoint(hers)
    assert all("score" not in option for item in hers["items"] for option in item["options"])
    staff = client.get("/api/meta/screening-instruments/epds/", **clinic.provider_auth).json()
    assert staff["threshold"] == 13 and "score" in staff["items"][0]["options"][0]
