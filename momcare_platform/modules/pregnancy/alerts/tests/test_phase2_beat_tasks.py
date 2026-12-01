"""Phase 2: the beat jobs that live in modules -- the escalation clock and the
AI sweeps -- run the same code as their cron commands, under the sanctioned RLS
bypass, and write the heartbeat /health/ reads."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone

from momcare_platform.core.common import heartbeat
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db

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


def _patient(hospital, name="Ayesha"):
    return onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": name, "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )


def _open_alert_due(hospital):
    patient = _patient(hospital, name="Escalation")
    VitalReading.objects.create(
        pregnancy=patient.current_pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        **HIGH_VITALS,
    )
    alert = Alert.objects.get(pregnancy=patient.current_pregnancy)
    # Back on the first rung, raised long ago: due to climb on the next sweep.
    Alert.objects.filter(pk=alert.pk).update(raised_at=timezone.now() - timedelta(hours=6), tier=1)
    return alert


def test_the_beat_escalation_task_sweeps_every_hospital_and_beats(make_hospital):
    from momcare_platform.modules.pregnancy.alerts.tasks import escalate_due_alerts_task  # noqa: PLC0415

    alert = _open_alert_due(make_hospital("Beat Escalation Hospital"))
    assert heartbeat.last_seen(heartbeat.ESCALATION) is None

    moved = escalate_due_alerts_task()

    assert moved >= 1
    alert.refresh_from_db()
    assert alert.tier > 1
    assert heartbeat.last_seen(heartbeat.ESCALATION) is not None


def test_the_escalation_task_runs_under_the_rls_bypass(make_hospital):
    """A worker has no tenant; without bypass_rls() it would see zero alerts
    under the restricted role. Checked by asserting the bypass is entered."""
    from momcare_platform.modules.pregnancy.alerts import tasks  # noqa: PLC0415

    entered = []
    real = tasks.bypass_rls

    def spy():
        entered.append(True)
        return real()

    with patch.object(tasks, "bypass_rls", spy):
        tasks.escalate_due_alerts_task()
    assert entered == [True]


def test_the_cron_command_still_works_and_beats(make_hospital):
    _open_alert_due(make_hospital("Cron Escalation Hospital"))
    call_command("escalate_alerts")
    assert heartbeat.last_seen(heartbeat.ESCALATION) is not None


def test_the_ai_sweeps_task_runs_the_cron_command_once_at_a_time():
    from momcare_platform.modules.pregnancy.care_plans import tasks  # noqa: PLC0415

    with patch.object(tasks, "call_command") as command:
        tasks.run_ai_sweeps_task()
        command.assert_called_once_with("run_ai_sweeps")
        tasks.cache.add(tasks._SWEEP_LOCK, 1, 60)  # another run in progress
        tasks.run_ai_sweeps_task()
        command.assert_called_once()  # skipped, not run twice
