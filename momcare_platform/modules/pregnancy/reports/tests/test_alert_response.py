"""GET /api/reports/alert-response/ (Phase 17, design C8): response times by
clinician, location, level and source on hand-timed alerts; reach exactly as
the other reports; a fixed query count; the export."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.reports.tests.conftest import HIGH, get, post, reading

pytestmark = pytest.mark.django_db
URL = "/api/reports/alert-response/"


def _time(alert, *, raised_minutes_ago, ack_after=None, by=None, resolve_after=None, resolution="", tier=1):
    raised = timezone.now() - timedelta(minutes=raised_minutes_ago)
    fields = {"raised_at": raised, "tier": tier, "ladder_started_at": None}
    if ack_after is not None:
        fields |= {
            "acknowledged_at": raised + timedelta(minutes=ack_after),
            "acknowledged_by": by,
            "status": "acknowledged",
        }
    if resolve_after is not None:
        fields |= {
            "resolved_at": raised + timedelta(minutes=resolve_after),
            "status": "resolved",
            "resolution": resolution,
        }
    Alert.objects.filter(pk=alert.pk).update(**fields)


@pytest.fixture
def timed(hospital):
    """first (main): acknowledged by the provider after 10 min, resolved by a
    clinician after 40. third (North Wing): closed by recovery after 90 min,
    never acknowledged, it reached tier 3."""
    first = Alert.objects.get(pregnancy=hospital.first.current_pregnancy)
    third = Alert.objects.get(pregnancy=hospital.third.current_pregnancy)
    _time(first, raised_minutes_ago=120, ack_after=10, by=hospital.provider, resolve_after=40, resolution="handled")
    _time(third, raised_minutes_ago=200, resolve_after=90, resolution="recovered", tier=3)
    return hospital


def by_key(body):
    return {group["key"]: group for group in body["groups"]}


def test_by_clinician(client, timed):
    response = get(client, URL, timed.admin_auth, group_by="clinician")
    assert response.status_code == 200, response.content
    body = response.json()
    groups = by_key(body)
    provider = groups[str(timed.provider.pk)]
    assert provider["label"] == timed.provider.get_full_name()
    assert provider["alerts"] == 1 and provider["acknowledged"] == 1
    assert provider["time_to_acknowledge"] == {"median_minutes": 10.0, "p90_minutes": 10.0}
    assert provider["resolved_by_clinician"] == 1
    assert provider["time_to_resolve"] == {"median_minutes": 40.0, "p90_minutes": 40.0}
    nobody = groups[None]
    assert nobody["label"] == "Not acknowledged" and nobody["alerts"] == 1
    assert nobody["time_to_acknowledge"]["median_minutes"] is None
    # Closed by recovery: counted apart, never as a clinician's response time.
    assert nobody["resolved_by_recovery"] == 1 and nobody["time_to_resolve"]["median_minutes"] is None
    assert nobody["resolved_without_acknowledgement"] == 1
    assert nobody["highest_tier"] == 3 and nobody["reached_tier_3"] == 1
    totals = body["totals"]
    assert totals["alerts"] == 2 and totals["still_open"] == 0 and totals["acknowledged"] == 1
    # Hospital B's High alert never reaches A's figures.
    assert sum(g["alerts"] for g in body["groups"]) == 2


def test_by_location_level_and_source(client, timed):
    location = by_key(get(client, URL, timed.admin_auth, group_by="location").json())
    assert location[str(timed.main.pk)]["alerts"] == 1 and location[str(timed.north.pk)]["label"] == "North Wing"
    level = by_key(get(client, URL, timed.admin_auth, group_by="level").json())
    assert level["high"]["alerts"] == 2 and level["high"]["label"] == "High"
    source = by_key(get(client, URL, timed.admin_auth, group_by="source").json())
    assert source["vitals"]["alerts"] == 2
    assert get(client, URL, timed.admin_auth, group_by="weather").status_code == 400


def test_a_transferred_alert_counts_on_the_receivers_clock(client, timed):
    first = Alert.objects.get(pregnancy=timed.first.current_pregnancy)
    # Its ladder restarted 60 min after the raise (as a transfer does); acknowledged 10 min later.
    Alert.objects.filter(pk=first.pk).update(
        ladder_started_at=first.raised_at + timedelta(minutes=60),
        acknowledged_at=first.raised_at + timedelta(minutes=70),
    )
    provider = by_key(get(client, URL, timed.admin_auth).json())[str(timed.provider.pk)]
    assert provider["time_to_acknowledge"]["median_minutes"] == 10.0


def test_reach_is_exactly_the_reports_reach(client, timed):
    manager = get(client, URL, timed.manager_auth, group_by="location").json()
    assert [g["key"] for g in manager["groups"]] == [str(timed.north.pk)]
    assert get(client, URL, timed.admin_auth, location=str(timed.north.pk)).json()["totals"]["alerts"] == 1
    assert get(client, URL, timed.manager_auth, location=str(timed.main.pk)).status_code == 404
    assert get(client, URL, timed.provider_auth).status_code == 403
    assert get(client, URL, timed.mother_auth).status_code == 403
    assert get(client, URL, timed.other_auth).json()["totals"]["alerts"] == 1
    assert get(client, URL, timed.admin_auth, **{"from": "2026-01-01", "to": "2027-06-01"}).status_code == 400


def test_the_query_count_does_not_grow_with_alerts(client, timed):
    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert get(client, URL, timed.admin_auth, group_by="clinician").status_code == 200
        return len(ctx.captured_queries)

    count()
    before = count()
    for n in range(4):
        mother = enrolled_mother(timed.a.org, f"alerting{n}@report.test", first_name=f"Alert{n}")
        mother.refresh_from_db()
        reading(mother.current_pregnancy, **HIGH)
        alert = Alert.objects.get(pregnancy=mother.current_pregnancy)
        by = timed.provider if n % 2 else timed.care_manager
        _time(alert, raised_minutes_ago=50 + n, ack_after=5 + n, by=by)
    assert count() == before
    assert before <= 25


def test_the_export_writes_one_row_per_group_and_the_total(client, timed):
    response = post(
        client,
        "/api/reports/exports/",
        timed.admin_auth,
        {"report": "alert_response", "format": "csv", "filters": {"group_by": "level"}},
    )
    assert response.status_code == 202, response.content
    export = client.get(f"/api/reports/exports/{response.json()['id']}/", **timed.admin_auth).json()
    assert export["status"] == "ready" and export["filters"]["group_by"] == "level"
    assert export["row_count"] == 2  # High + "All alerts"
    bad = post(
        client,
        "/api/reports/exports/",
        timed.admin_auth,
        {"report": "alert_response", "format": "pdf", "filters": {"group_by": "weather"}},
    )
    assert bad.status_code == 400
