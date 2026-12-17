"""Review batch 46: report figures that undid suppression or miscounted.

- A mental-health alert (raised exactly on a self-harm answer above 0) was
  counted exactly in the alert section and the alert-response report, beside
  the screening section's "<5".
- Device coverage ended the episode at the birth, so band days after it read
  as over 100%.
- A transferred-in mother counted as new AND transferred in at the receiver.
- The ANC export (a worker, in UTC) used UTC days where the screen used the
  hospital's.
"""

from __future__ import annotations

import zoneinfo
from datetime import datetime, timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert
from momcare_platform.modules.pregnancy.reports.tests.conftest import get, reading
from momcare_platform.modules.pregnancy.transfers.models import PatientTransfer
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db
EXEC = "/api/reports/executive/"


def test_a_self_harm_alert_is_never_an_exact_count(client, hospital):
    raise_source_alert(hospital.first.current_pregnancy, source="mental_health", level="high", reason="Screening")
    body = get(client, EXEC, hospital.admin_auth).json()["alerts"]
    assert body["by_source"]["mental_health"] == "<5"
    assert body["raised"] == 2  # the two vitals alerts only: no subtraction recovers it
    assert body["by_level"]["high"] == 2
    groups = get(client, "/api/reports/alert-response/?group_by=source", hospital.admin_auth).json()
    assert "mental_health" not in [g["key"] for g in groups["groups"]]
    assert groups["totals"]["alerts"] == 2


def test_band_coverage_runs_to_the_discharge_not_the_birth(client, hospital):
    preg = hospital.second.current_pregnancy
    now = timezone.now()
    Pregnancy.objects.filter(pk=preg.pk).update(
        created_at=now - timedelta(days=20),
        outcome_date=(now - timedelta(days=10)).date(),
        discharged_at=now,
        status=Pregnancy.STATUS_DELIVERED,
    )
    for days_ago in (1, 2, 3):
        reading(preg, when=now - timedelta(days=days_ago), source=VitalReading.SOURCE_DEVICE)
    today = timezone.localdate()
    # The birth falls before the window: she was dropped from the days while
    # her band days stayed counted.
    window = f"?from={today - timedelta(days=5)}&to={today}"
    body = get(client, EXEC + window, hospital.admin_auth).json()["device_coverage"]
    assert body["band_reading_days"] == 3
    assert body["patient_days"] >= 6  # her six days of the window, still under care
    assert body["band_reading_days"] <= body["patient_days"]


def test_a_transferred_in_mother_is_not_also_new(client, hospital):
    """Her rows keep the sender's created_at; a completed transfer to the
    receiver after it marks them as the sender's enrolment."""
    far = hospital.far
    PatientTransfer.objects.create(
        patient=far,
        from_organization=hospital.b.org,
        to_organization=hospital.a.org,
        status=PatientTransfer.STATUS_COMPLETED,
        completed_at=timezone.now(),
        reason="moved",
        requested_by=hospital.b_provider,
    )
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    with bypass_rls():
        type(far).objects.filter(pk=far.pk).update(
            location=hospital.a.org.locations.first(), organization=hospital.a.org
        )
    body = get(client, EXEC, hospital.admin_auth).json()["enrolment"]["totals"]
    assert body["transferred_in"] == 1
    assert body["new_patients"] == 3 and body["new_pregnancies"] == 3


def test_the_anc_report_counts_days_in_the_hospitals_zone_whatever_zone_is_active(hospital):
    """A BP at 01:00 Karachi on the 28+0 day is 20:00 UTC the day before."""
    from momcare_platform.modules.pregnancy.reports import anc  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reports.scope import ReportScope, resolve_period  # noqa: PLC0415

    tz = zoneinfo.ZoneInfo("Asia/Karachi")
    preg = hospital.second.current_pregnancy
    today = timezone.localtime(timezone.now(), tz).date()
    t3_start = today - timedelta(days=2)
    Pregnancy.objects.filter(pk=preg.pk).update(edd=t3_start + timedelta(days=84))
    at = datetime.combine(t3_start, datetime.min.time()).replace(hour=1, tzinfo=tz)
    # Her earlier readings fall before the third trimester: only this one counts.
    VitalReading.objects.filter(pregnancy=preg).update(recorded_at=at - timedelta(days=20))
    reading(preg, when=at, systolic_bp=118, diastolic_bp=76)
    scope = ReportScope.from_json(hospital.a.org.pk, None)
    period = resolve_period(str(today - timedelta(days=30)), str(today), tz=tz)
    with timezone.override(tz):
        screen = anc.build_anc_indicators(scope, period)
    with timezone.override(zoneinfo.ZoneInfo("UTC")):
        worker = anc.build_anc_indicators(scope, period)
    for result in (screen, worker):
        result.pop("generated_at", None)
    assert worker == screen
