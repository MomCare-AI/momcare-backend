"""GET /api/reports/executive/: figures, reach, tenancy and query count."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.reports.tests.conftest import HIGH, get, reading
from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading

pytestmark = pytest.mark.django_db
URL = "/api/reports/executive/"


def test_admin_gets_every_section_for_her_hospital_only(client, hospital):
    response = get(client, URL, hospital.admin_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    for section in ("risk", "enrolment", "alerts", "staff_workload", "device_coverage", "lab_reviews", "appointments"):
        assert section in body
    current = body["risk"]["current"]
    # Three mothers at A (two High, one Low); B's High mother is not counted.
    assert current["total"] == 3
    assert current["high"] == 2
    assert current["low"] == 1
    assert current["needing_attention"] == 2
    assert body["alerts"]["raised"] == 2
    assert body["alerts"]["by_level"]["high"] == 2
    assert body["enrolment"]["totals"]["new_pregnancies"] == 3
    assert body["enrolment"]["active_pregnancies_now"] == 3
    assert len(body["enrolment"]["trend"]) == 6
    assert body["scope"]["location_ids"] is None


def test_other_hospital_sees_none_of_this_hospital(client, hospital):
    body = get(client, URL, hospital.other_auth).json()
    assert body["risk"]["current"]["total"] == 1
    assert body["alerts"]["raised"] == 1
    users = {m["user_id"] for m in body["staff_workload"]["members"]}
    assert str(hospital.provider.pk) not in users
    assert str(hospital.b_provider.pk) in users


def test_time_to_acknowledge_median_and_p90(client, hospital):
    alerts = list(Alert.objects.filter(pregnancy__patient__organization=hospital.a.org).order_by("raised_at"))
    assert len(alerts) == 2
    # Raised hours ago and acknowledged before now, over an explicit window:
    # acknowledgements in the future (raised just before midnight + 30 min)
    # fell outside the report's day and the workload count read 1.
    raised_at = timezone.now() - timedelta(hours=3)
    for alert, minutes in zip(alerts, (10, 30), strict=True):
        Alert.objects.filter(pk=alert.pk).update(
            raised_at=raised_at,
            ladder_started_at=None,
            acknowledged_at=raised_at + timedelta(minutes=minutes),
            acknowledged_by=hospital.provider,
            status=Alert.STATUS_ACKNOWLEDGED,
        )
    today = timezone.localdate()
    # One day either side: the hospital's zone may be a day ahead of UTC.
    window = f"?from={today - timedelta(days=30)}&to={today + timedelta(days=1)}"
    body = get(client, URL + window, hospital.admin_auth).json()
    ack = body["alerts"]["time_to_acknowledge"]
    assert ack["alerts"] == 2
    assert ack["median_minutes"] == 20.0
    assert ack["p90_minutes"] == 28.0
    member = next(m for m in body["staff_workload"]["members"] if m["user_id"] == str(hospital.provider.pk))
    assert member["alerts_acknowledged"] == 2
    assert member["active_patients"] == 2


def test_device_coverage_counts_band_days(client, hospital):
    preg = hospital.second.current_pregnancy
    now = timezone.now()
    for days_ago in (0, 1, 1):
        reading(preg, when=now - timedelta(days=days_ago, minutes=1), source=VitalReading.SOURCE_DEVICE)
    Device.objects.create(
        organization=hospital.a.org, serial_number="RPT-1", assigned_pregnancy=preg, status=Device.STATUS_ASSIGNED
    )
    body = get(client, URL, hospital.admin_auth).json()["device_coverage"]
    assert body["band_reading_days"] in (2, 3)  # two distinct days (three near midnight in some zones)
    assert body["patient_days"] >= 3
    assert body["active_pregnancies_with_band_now"] == 1
    assert body["band_coverage_percent"] is not None


def test_location_filter_and_its_404s(client, hospital):
    body = get(client, URL, hospital.admin_auth, location=str(hospital.north.pk)).json()
    assert body["risk"]["current"]["total"] == 1
    assert body["scope"]["location_ids"] == [str(hospital.north.pk)]
    other_branch = hospital.far.location
    assert get(client, URL, hospital.admin_auth, location=str(other_branch.pk)).status_code == 404
    assert get(client, URL, hospital.admin_auth, location="not-a-uuid").status_code == 404


def test_location_manager_is_limited_to_her_branches(client, hospital):
    response = get(client, URL, hospital.manager_auth)
    assert response.status_code == 200
    body = response.json()
    assert body["scope"]["location_ids"] == [str(hospital.north.pk)]
    assert body["risk"]["current"]["total"] == 1
    assert body["alerts"]["raised"] == 1
    # A branch of her hospital she does not manage is "not found".
    assert get(client, URL, hospital.manager_auth, location=str(hospital.main.pk)).status_code == 404


@pytest.mark.parametrize("who", ["nurse_auth", "provider_auth", "care_manager_auth", "mother_auth"])
def test_others_are_refused(client, hospital, who):
    assert get(client, URL, getattr(hospital, who)).status_code == 403


def test_period_validation(client, hospital):
    assert get(client, URL, hospital.admin_auth, **{"from": "2026-13-01"}).status_code == 400
    assert get(client, URL, hospital.admin_auth, **{"to": "9999-12-31"}).status_code == 400  # overflowed: a 500
    assert get(client, URL, hospital.admin_auth, **{"from": "2026-06-02", "to": "2026-06-01"}).status_code == 400
    assert get(client, URL, hospital.admin_auth, **{"from": "2025-01-01", "to": "2026-06-01"}).status_code == 400
    response = get(client, URL, hospital.admin_auth, **{"from": "2026-01-15", "to": "2026-03-10"})
    assert response.status_code == 200
    assert [m["month"] for m in response.json()["enrolment"]["trend"]] == ["2026-01", "2026-02", "2026-03"]


def test_query_count_does_not_grow_with_patients(client, hospital):
    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert get(client, URL, hospital.admin_auth).status_code == 200
        return len(ctx.captured_queries)

    count()  # warm the per-request caches (organisation status, AI config)
    before = count()
    for n in range(4):
        mother = enrolled_mother(hospital.a.org, f"more{n}@report.test", first_name=f"More{n}")
        mother.refresh_from_db()
        reading(mother.current_pregnancy, **HIGH)
    assert count() == before
    # Phase 18: +3 (births, their babies, the screening counts).
    assert before <= 43
