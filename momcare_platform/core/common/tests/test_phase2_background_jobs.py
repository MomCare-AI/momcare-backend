"""Phase 2: the dispatch seam, queued emails, debounced AI summaries, beat jobs,
heartbeats and /health/.

"Queued mode" here means ``BACKGROUND_JOBS_ENABLED`` switched on with
``Task.apply_async`` recorded instead of sent, so no Redis server is needed: the
test sees exactly what the web process would hand to the broker, and when.
The real broker path is proven separately against a local Redis (see the
design doc) and by the opt-in test at the bottom of this file.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from celery.app.task import Task
from celery.beat import ScheduleEntry
from celery.schedules import crontab
from celery.schedules import schedule as interval
from django.apps import apps as django_apps
from django.conf import settings
from django.core import mail
from django.utils import timezone

from momcare_platform.core.ai.models import AISummary
from momcare_platform.core.common import heartbeat
from momcare_platform.core.common.mail import EmailOutcome, send_password_reset
from momcare_platform.core.common.tasks import QUEUED, RAN_INLINE, enqueue, heartbeat_task
from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db

VitalReading = django_apps.get_model("monitoring", "VitalReading")
RiskAssessment = django_apps.get_model("monitoring", "RiskAssessment")
Alert = django_apps.get_model("alerts", "Alert")

LOW_VITALS = {
    "systolic_bp": 110,
    "diastolic_bp": 70,
    "heart_rate": 75,
    "body_temp_f": 98.6,
    "hemoglobin": 12.0,
    "blood_glucose": 90,
    "stress_score": 2,
    "phys_activity_score": 7,
}
HIGH_VITALS = {
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "heart_rate": 130,
    "body_temp_f": 103.0,
    "hemoglobin": 6.0,
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}


@pytest.fixture
def queued(settings):
    """Switch the seam to "broker configured" and record what would be sent."""
    settings.BACKGROUND_JOBS_ENABLED = True
    sent: list[tuple[str, list, dict]] = []

    def record(self, args=None, kwargs=None, **options):
        sent.append((self.name, list(args or []), options))

    with patch.object(Task, "apply_async", record):
        yield sent


@pytest.fixture
def openrouter_calls():
    """Count every call that would leave for OpenRouter."""
    calls = []

    def fake(*args, **kwargs):
        calls.append(args)

    with (
        patch("momcare_platform.core.ai.openrouter_client.generate", side_effect=fake),
        patch("momcare_platform.core.ai.openrouter_client.generate_researched", side_effect=fake),
    ):
        yield calls


def _patient(hospital, name="Ayesha"):
    return onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": name, "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )


# -- the seam -----------------------------------------------------------------


def test_without_a_broker_the_job_runs_inline_at_once(settings):
    settings.BACKGROUND_JOBS_ENABLED = False
    ran = []
    with patch.object(Task, "apply_async") as send:
        outcome = enqueue(heartbeat_task, inline=lambda: ran.append("inline"))
    assert outcome == RAN_INLINE
    assert ran == ["inline"]
    send.assert_not_called()


def test_with_a_broker_the_job_is_sent_only_after_the_commit(queued, django_capture_on_commit_callbacks):
    ran = []
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        outcome = enqueue(heartbeat_task, inline=lambda: ran.append("inline"))
    assert outcome == QUEUED
    assert queued == []  # nothing left while the transaction is open
    for callback in callbacks:
        callback()
    assert [name for name, _, _ in queued] == ["common.heartbeat"]
    assert ran == []  # the inline form never runs when the broker took it


def test_if_the_broker_refuses_the_worker_form_runs_instead(settings, django_capture_on_commit_callbacks):
    settings.BACKGROUND_JOBS_ENABLED = True
    with patch.object(Task, "apply_async", side_effect=ConnectionError("redis down")):
        with django_capture_on_commit_callbacks(execute=True):
            enqueue(heartbeat_task)
    assert heartbeat.last_seen(heartbeat.WORKER) is not None


def test_queues_are_routed_by_task_name():
    from config.celery_app import app  # noqa: PLC0415

    def queue_of(name):
        return app.amqp.router.route({}, name)["queue"].name

    assert queue_of("email.send") == "email"
    assert queue_of("ai.generate_summary") == "ai"
    assert queue_of("care_plans.process_assessment") == "ai"
    assert queue_of("care_plans.run_ai_sweeps") == "ai"
    assert queue_of("alerts.escalate_due_alerts") == "default"
    assert queue_of("common.heartbeat") == "default"


def test_beat_schedules_every_job_the_crons_run():
    schedule = {entry["task"]: entry["schedule"] for entry in settings.CELERY_BEAT_SCHEDULE.values()}
    assert schedule["alerts.escalate_due_alerts"] == 60.0
    assert schedule["common.heartbeat"] == 60.0
    assert schedule["care_plans.run_ai_sweeps"] == 15 * 60.0
    assert schedule["common.flush_expired_tokens"] == crontab(hour=21, minute=10)
    from config.celery_app import app  # noqa: PLC0415

    app.loader.import_default_modules()
    for task_name in schedule:
        assert task_name in app.tasks, f"beat would send {task_name}, which no worker knows"


# -- the daily jobs run at a clock time ---------------------------------------

# Beat keeps "last run" in a local file that every deploy loses, and a fresh
# file stamps each entry "last run: now". A 24-hour interval then comes due 24
# hours after beat's start: with beat deployed more often than once a day, never.
DAILY_JOBS = {
    "flush-expired-tokens": (21, 10),
    "prune-notifications": (21, 20),
    "prune-auth-events": (21, 30),
    "prune-ambulance-positions": (21, 40),
}


def test_the_daily_jobs_are_on_a_clock_time_and_no_job_waits_a_day_from_start():
    # The hours below are read in this zone: 21:10 UTC is 02:10 in Pakistan.
    assert settings.CELERY_TIMEZONE == "UTC"
    for name, (hour, minute) in DAILY_JOBS.items():
        when = settings.CELERY_BEAT_SCHEDULE[name]["schedule"]
        assert isinstance(when, crontab), f"{name} is an interval, not a clock time"
        # Equal to the plain daily crontab: every day of the week, month and year.
        assert when == crontab(hour=hour, minute=minute), name

    for name, entry in settings.CELERY_BEAT_SCHEDULE.items():
        when = entry["schedule"]
        if isinstance(when, crontab):
            continue
        # An interval, however it is written: seconds, a timedelta, or
        # Celery's own schedule object around either.
        every = when.run_every if isinstance(when, interval) else when
        seconds = every.total_seconds() if isinstance(every, timedelta) else every
        assert isinstance(seconds, int | float), f"{name}: a kind of schedule this test cannot read"
        assert seconds < 24 * 60 * 60, f"{name}: an interval of a day or more restarts with every beat deploy"


@pytest.mark.parametrize(
    "started",
    [
        datetime(2026, 12, 24, 3, 0, tzinfo=UTC),
        datetime(2026, 12, 24, 14, 0, tzinfo=UTC),
        datetime(2026, 12, 24, 20, 59, tzinfo=UTC),  # a second deploy the same day
        datetime(2026, 12, 24, 23, 30, tzinfo=UTC),  # after the hour: the next night
    ],
)
def test_a_beat_restart_does_not_move_a_daily_job(started):
    """Celery's own entry, built the way beat builds it from a fresh schedule
    file (no ``last_run_at``): whenever beat started, the job is first sent at
    its next clock time, not at start and not 24 hours after it."""
    from config.celery_app import app  # noqa: PLC0415

    for name, (hour, minute) in DAILY_JOBS.items():
        with patch.object(app, "now", return_value=started):
            entry = ScheduleEntry(**dict(settings.CELERY_BEAT_SCHEDULE[name], name=name, app=app))
            due, seconds = entry.is_due()
        expected = started.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if expected <= started:
            expected += timedelta(days=1)

        assert due is False, f"{name} would run the moment beat starts"
        assert started + timedelta(seconds=seconds) == expected, name


# -- the reading POST makes no AI call when a broker exists -----------------


def test_no_openrouter_call_happens_inside_the_reading_post(
    client, make_hospital, auth, queued, openrouter_calls, django_capture_on_commit_callbacks
):
    hospital = make_hospital("No AI In Request Hospital")
    patient = _patient(hospital)
    queued.clear()
    openrouter_calls.clear()

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"/api/pregnancies/{patient.current_pregnancy.id}/readings/",
            data=json.dumps({"source": "manual", **{k: str(v) for k, v in HIGH_VITALS.items()}}),
            content_type="application/json",
            **auth(hospital.admin.email),
        )

    assert response.status_code == 201, response.content
    assert openrouter_calls == []  # nothing left for the AI provider inside the request
    names = [name for name, _, _ in queued]
    assert "care_plans.process_assessment" in names  # plan + reading advice, on the ai queue
    assert "ai.generate_summary" in names  # the risk level changed: a summary is due
    # Scoring and alerting are still synchronous: the request's answer is final.
    assert RiskAssessment.objects.filter(reading_id=response.json()["id"]).exists()


def test_the_same_reading_post_without_a_broker_still_runs_inline(
    client, make_hospital, auth, openrouter_calls, settings
):
    """Production today: no Redis, so nothing changes -- the work happens in the request."""
    settings.BACKGROUND_JOBS_ENABLED = False
    hospital = make_hospital("Inline Reading Hospital")
    patient = _patient(hospital)
    openrouter_calls.clear()

    response = client.post(
        f"/api/pregnancies/{patient.current_pregnancy.id}/readings/",
        data=json.dumps({"source": "manual", **{k: str(v) for k, v in HIGH_VITALS.items()}}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 201
    assert openrouter_calls, "without a broker the AI work still runs inline"


# -- AI summary debounce and coalescing --------------------------------------


def test_a_burst_of_readings_queues_one_summary_job_per_patient(
    make_hospital, queued, openrouter_calls, django_capture_on_commit_callbacks
):
    patient = _patient(make_hospital("Coalesce Hospital"))
    queued.clear()

    with django_capture_on_commit_callbacks(execute=True):
        for minutes in range(3):
            VitalReading.objects.create(
                pregnancy=patient.current_pregnancy,
                recorded_at=timezone.now() - timedelta(minutes=minutes),
                source=VitalReading.SOURCE_MANUAL,
                **HIGH_VITALS,
            )

    summary_jobs = [(args, options) for name, args, options in queued if name == "ai.generate_summary"]
    assert len(summary_jobs) == 1
    args, options = summary_jobs[0]
    assert args == [str(patient.pk), False]
    assert options["countdown"] == settings.MOMCARE_AI_SUMMARY_COALESCE_SECONDS
    # One care plan job per reading is still right: each reading is its own input.
    assert sum(1 for name, _, _ in queued if name == "care_plans.process_assessment") == 3


def test_the_queued_summary_job_writes_the_summary_under_its_own_rls_bypass(make_hospital):
    from momcare_platform.core.ai.tasks import generate_summary_task  # noqa: PLC0415

    patient = _patient(make_hospital("Worker Summary Hospital"))
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Written by the worker."):
        generate_summary_task(str(patient.pk), False)
    assert AISummary.objects.get(patient=patient).content == "Written by the worker."


def test_a_queued_reading_summary_never_unfreezes_a_deactivated_patient(make_hospital):
    from momcare_platform.core.ai.tasks import generate_summary_task  # noqa: PLC0415

    patient = _patient(make_hospital("Frozen Summary Hospital"))
    patient.is_active = False
    patient.save(update_fields=["is_active", "updated_at"])
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Should not run.") as gen:
        generate_summary_task(str(patient.pk), False)
    assert not gen.called


def test_the_deactivation_summary_is_queued_even_while_a_reading_job_is_pending(
    make_hospital, queued, django_capture_on_commit_callbacks
):
    from momcare_platform.core.ai.services import schedule_patient_summary  # noqa: PLC0415

    patient = _patient(make_hospital("Deactivation Queue Hospital"))
    queued.clear()
    with django_capture_on_commit_callbacks(execute=True):
        schedule_patient_summary(patient)
        schedule_patient_summary(patient, deactivated=True)
    assert [args for name, args, _ in queued if name == "ai.generate_summary"] == [
        [str(patient.pk), False],
        [str(patient.pk), True],
    ]


# -- signals fire on create only ---------------------------------------------


def test_a_risk_review_save_does_not_rerun_the_care_plan(make_hospital, openrouter_calls):
    patient = _patient(make_hospital("Care Plan Review Save Hospital"))
    reading = VitalReading.objects.create(
        pregnancy=patient.current_pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        **HIGH_VITALS,
    )
    assessment = RiskAssessment.objects.get(reading=reading)
    openrouter_calls.clear()

    with patch("momcare_platform.modules.pregnancy.care_plans.services.generate_for_assessment") as plan:
        assessment.review_status = RiskAssessment.REVIEW_REVIEWED
        assessment.confirmed_risk_level = RiskAssessment.LEVEL_HIGH
        assessment.save()

    plan.assert_not_called()
    assert openrouter_calls == []


# -- emails ---------------------------------------------------------------------


def test_without_a_broker_an_email_is_sent_in_the_request(make_hospital, settings):
    settings.BACKGROUND_JOBS_ENABLED = False
    hospital = make_hospital("Inline Mail Hospital")
    outcome = send_password_reset(hospital.admin, "https://example.test/reset")
    assert outcome is EmailOutcome.SENT and bool(outcome) is True
    assert len(mail.outbox) == 1


def test_with_a_broker_an_email_is_queued_and_delivered_by_the_worker(
    make_hospital, settings, django_capture_on_commit_callbacks
):
    settings.BACKGROUND_JOBS_ENABLED = True  # apply_async runs eagerly under the test settings
    hospital = make_hospital("Queued Mail Hospital")
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        outcome = send_password_reset(hospital.admin, "https://example.test/reset")
    assert outcome is EmailOutcome.QUEUED and bool(outcome) is True
    assert mail.outbox == []  # not in the request
    for callback in callbacks:
        callback()
    assert len(mail.outbox) == 1
    assert "https://example.test/reset" in mail.outbox[0].body


def test_staff_invite_reports_queued_honestly(client, make_hospital, auth, queued, django_capture_on_commit_callbacks):
    hospital = make_hospital("Queued Invite Hospital")
    headers = auth(hospital.admin.email)

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            "/api/staff/",
            data=json.dumps(
                {
                    "email": "q.nurse@example.test",
                    "first_name": "Nadia",
                    "last_name": "Khan",
                    "role_code": settings.ROLE_HOSPITAL_ADMIN,
                },
            ),
            content_type="application/json",
            **headers,
        )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["email_sent"] is True
    assert body["email_status"] == "queued"
    assert [name for name, _, _ in queued if name == "email.send"]

    with django_capture_on_commit_callbacks(execute=True):
        resent = client.post(
            f"/api/staff/{body['id']}/resend-invite/", data="{}", content_type="application/json", **headers
        )
    assert resent.json()["email_status"] == "queued"
    assert resent.json()["detail"] == "Invitation is being sent."


def test_staff_invite_without_a_broker_says_sent_or_failed(client, make_hospital, auth):
    hospital = make_hospital("Inline Invite Hospital")
    headers = auth(hospital.admin.email)
    body = dict(first_name="Nadia", last_name="Khan", role_code=settings.ROLE_HOSPITAL_ADMIN)

    sent = client.post(
        "/api/staff/", data=json.dumps({"email": "a@example.test", **body}), content_type="application/json", **headers
    )
    with patch("momcare_platform.core.common.mail.send_mail", side_effect=OSError("smtp down")):
        failed = client.post(
            "/api/staff/",
            data=json.dumps({"email": "b@example.test", **body}),
            content_type="application/json",
            **headers,
        )

    assert (sent.json()["email_sent"], sent.json()["email_status"]) == (True, "sent")
    assert (failed.json()["email_sent"], failed.json()["email_status"]) == (False, "failed")


def test_the_email_task_raises_so_celery_retries():
    from momcare_platform.core.common.tasks import send_email_task  # noqa: PLC0415

    with patch("momcare_platform.core.common.mail.send_mail", side_effect=OSError("smtp down")):
        with pytest.raises(OSError):
            send_email_task.run("Subject", "Body", "x@example.test")
    assert send_email_task.max_retries == 4


# -- escalation, heartbeats, token cleanup -----------------------------------


def test_flush_expired_tokens_task_runs_the_simplejwt_command():
    from momcare_platform.core.common.tasks import flush_expired_tokens_task  # noqa: PLC0415

    with patch("momcare_platform.core.common.tasks.call_command") as command:
        flush_expired_tokens_task()
    command.assert_called_once_with("flushexpiredtokens")


# -- /health/ --------------------------------------------------------------------


def test_health_without_redis_is_ready_and_says_so(client, settings):
    settings.REDIS_CONFIGURED = False
    settings.BACKGROUND_JOBS_ENABLED = False
    body = client.get("/health/").json()
    assert body["status"] == "ok" and body["database"] == "ok"
    assert body["redis"] == "not configured"
    assert body["worker"]["state"] == "not configured"
    assert body["background_jobs"] == "inline"
    assert body["escalation"]["state"] == "never"
    assert "ai_provider" in body


def test_health_reports_heartbeat_ages(client, settings):
    settings.BACKGROUND_JOBS_ENABLED = True
    heartbeat_task()
    heartbeat.beat(heartbeat.ESCALATION)
    body = client.get("/health/").json()
    assert body["worker"]["state"] == "ok" and body["worker"]["age_seconds"] <= 5
    assert body["escalation"]["state"] == "ok"


def test_a_stopped_clock_is_reported_stale(client):
    from django.core.cache import cache  # noqa: PLC0415

    cache.set("heartbeat:escalation", (timezone.now() - timedelta(minutes=30)).isoformat())
    body = client.get("/health/").json()
    assert body["escalation"]["state"] == "stale"
    assert body["escalation"]["age_seconds"] >= 30 * 60


def test_redis_down_is_reported_but_never_fails_readiness(client, settings):
    settings.REDIS_CONFIGURED = True
    settings.REDIS_URL = "redis://127.0.0.1:1/0"  # nothing listens on port 1
    response = client.get("/health/")
    assert response.status_code == 200
    assert response.json()["redis"] == "down"


# -- opt-in: a real Redis round trip ----------------------------------------------


@pytest.mark.skipif(not os.environ.get("MOMCARE_TEST_REDIS_URL"), reason="set MOMCARE_TEST_REDIS_URL to run")
def test_a_job_really_lands_on_its_redis_queue(settings):
    """Run with e.g. MOMCARE_TEST_REDIS_URL=redis://localhost:6379/15. Sends to a
    real broker (no worker needed) and reads the message back off the list."""
    import redis  # noqa: PLC0415
    from celery import Celery  # noqa: PLC0415

    url = os.environ["MOMCARE_TEST_REDIS_URL"]
    app = Celery("momcare_platform_test", broker=url)
    app.conf.task_routes = settings.CELERY_TASK_ROUTES
    app.conf.task_default_queue = settings.CELERY_TASK_DEFAULT_QUEUE
    client = redis.Redis.from_url(url)
    client.delete("email", "ai", "default")

    app.send_task("email.send", args=["s", "b", "x@example.test"])
    app.send_task("ai.generate_summary", args=["00000000-0000-0000-0000-000000000000", False])

    assert client.llen("email") == 1
    assert client.llen("ai") == 1
    client.delete("email", "ai", "default")
