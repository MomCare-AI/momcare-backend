"""Phase 2: the main list endpoints cost a fixed number of queries per page,
whatever the number of rows on it (no N+1), and the two lists that used to be
paginated in Python now page in the database.

Each test measures the same request with a few rows and with more rows; an
N+1 shows up as a count that grows with the rows. The absolute ceiling
(``django_assert_max_num_queries``) catches a regression that adds a fixed
cost too.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.monitoring.models import ClinicalTag
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db

VitalReading = django_apps.get_model("monitoring", "VitalReading")
Alert = django_apps.get_model("alerts", "Alert")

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
def hospital_with(make_hospital, make_staff):
    """A hospital with ``n`` patients, each with one high reading (and so an
    open alert), plus ``n`` staff members."""

    def _make(name, n):
        hospital = make_hospital(name)
        for i in range(n):
            patient = onboard_patient(
                organization=hospital.org,
                patient_data={"first_name": f"Patient{chr(65 + i)}", "last_name": "Bibi"},
                pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20 + i)},
            )
            VitalReading.objects.create(
                pregnancy=patient.current_pregnancy,
                recorded_at=timezone.now() - timedelta(minutes=i),
                source=VitalReading.SOURCE_MANUAL,
                **HIGH_VITALS,
            )
            make_staff(hospital.org, settings.ROLE_HOSPITAL_ADMIN, f"{name.split()[0].lower()[:6]}{i}@staff.test")
        return hospital

    return _make


def _queries(client, url, headers) -> int:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(url, **headers)
    assert response.status_code == 200, response.content
    # SELECTs only: the audit-log write and its savepoints depend on what was
    # logged recently, not on how many rows the page holds.
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))


@pytest.mark.parametrize(
    "url",
    [
        "/api/patients/",
        "/api/alerts/",
        "/api/staff/",
        "/api/patients/worklist/",
        "/api/locations/",
        "/api/patient-requests/",
    ],
)
def test_list_query_count_does_not_grow_with_rows(client, auth, hospital_with, url):
    small = hospital_with("Small Query Hospital", 2)
    large = hospital_with("Large Query Hospital", 6)

    few = _queries(client, url, auth(small.admin.email))
    many = _queries(client, url, auth(large.admin.email))

    assert many == few, f"{url}: {few} queries for 2 rows but {many} for 6 -- a per-row query"


# /api/care-plans/ is NOT in the list above on purpose: each row embeds the
# whole layered plan (sections, weeks, advice, medications, notes), about a
# dozen queries per plan. It is bounded by the page size; making it flat needs a
# prefetch-aware rewrite of layered_section(). Deferred -- see the design doc.


def test_readings_list_query_count_does_not_grow_with_rows(client, auth, make_hospital):
    hospital = make_hospital("Readings Query Hospital")
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Rubina", "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )
    pregnancy = patient.current_pregnancy
    url = f"/api/pregnancies/{pregnancy.id}/readings/"
    headers = auth(hospital.admin.email)

    def add(count):
        for i in range(count):
            VitalReading.objects.create(
                pregnancy=pregnancy,
                recorded_at=timezone.now() - timedelta(hours=len(VitalReading.objects.all()) + i),
                source=VitalReading.SOURCE_MANUAL,
                **HIGH_VITALS,
            )

    add(2)
    _queries(client, url, headers)  # warm the per-request hospital-status cache
    few = _queries(client, url, headers)
    add(4)
    many = _queries(client, url, headers)
    assert many == few


def test_patient_list_stays_under_a_fixed_ceiling(client, auth, hospital_with, django_assert_max_num_queries):
    hospital = hospital_with("Ceiling Hospital", 4)
    headers = auth(hospital.admin.email)
    with django_assert_max_num_queries(25):
        assert client.get("/api/patients/?page_size=100", **headers).status_code == 200


# -- alerts and the worklist page in the database ------------------------------


def test_alerts_are_ordered_worst_first_then_oldest_and_counted_in_sql(client, auth, hospital_with):
    hospital = hospital_with("Alert Order Hospital", 5)
    alerts = list(Alert.objects.filter(pregnancy__patient__organization=hospital.org))
    # Mixed levels and ages, so the order is decided by both keys.
    levels = ["medium", "high", "medium", "high", "low"]
    for index, (alert, level) in enumerate(zip(alerts, levels, strict=True)):
        Alert.objects.filter(pk=alert.pk).update(level=level, raised_at=timezone.now() - timedelta(minutes=10 * index))

    headers = auth(hospital.admin.email)
    first = client.get("/api/alerts/?page_size=2", **headers).json()
    second = client.get("/api/alerts/?page_size=2&page=2", **headers).json()
    third = client.get("/api/alerts/?page_size=2&page=3", **headers).json()

    rows = first["results"] + second["results"] + third["results"]
    assert first["count"] == 5 and first["total_pages"] == 3
    assert [r["level"] for r in rows] == ["high", "high", "medium", "medium", "low"]
    highs = [r for r in rows if r["level"] == "high"]
    assert highs[0]["raised_at"] < highs[1]["raised_at"]  # oldest first inside a level
    assert len({r["id"] for r in rows}) == 5  # no row repeated or dropped across pages
    assert first["unacknowledged"] == 5  # the badge counts every page, not just this one


def test_alert_list_does_not_load_every_alert_to_render_a_page(client, auth, hospital_with):
    """Fault-injection guard for the old in-Python sort: with page_size=1 the
    page query must carry a LIMIT."""
    hospital = hospital_with("Alert Limit Hospital", 3)
    headers = auth(hospital.admin.email)
    with CaptureQueriesContext(connection) as ctx:
        client.get("/api/alerts/?page_size=1", **headers)
    alert_selects = [
        q["sql"]
        for q in ctx.captured_queries
        if 'FROM "alerts_alert"' in q["sql"] and "COUNT(" not in q["sql"].upper()
    ]
    assert alert_selects
    assert all("LIMIT" in sql for sql in alert_selects)


def test_worklist_pages_in_the_database_with_the_same_reasons(client, auth, make_hospital, make_staff):
    hospital = make_hospital("Worklist Page Hospital")
    doctor = make_staff(hospital.org, settings.ROLE_PROVIDER, "doc@worklist.test")
    from momcare_platform.core.staff.models import Staff  # noqa: PLC0415

    doctor_staff = Staff.objects.get(user=doctor)

    def patient(name, *, provider=None, reading_days_ago=None, history=False):
        p = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": name, "last_name": "Bibi"},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
        )
        pregnancy = p.current_pregnancy
        if provider:
            pregnancy.provider = provider
        if history:
            pregnancy.previous_c_section = Pregnancy.NO
        pregnancy.save()
        if reading_days_ago is not None:
            VitalReading.objects.create(
                pregnancy=pregnancy,
                recorded_at=timezone.now() - timedelta(days=reading_days_ago),
                source=VitalReading.SOURCE_MANUAL,
                **HIGH_VITALS,
            )
        return p

    three = patient("Three")  # no reading, no history, no clinician
    patient("None", provider=doctor_staff, reading_days_ago=1, history=True)  # no gaps: not listed
    one = patient("One", provider=doctor_staff, reading_days_ago=1)  # no history only
    two = patient("Two", reading_days_ago=10, history=True)  # stale reading + no clinician

    headers = auth(hospital.admin.email)
    first = client.get("/api/patients/worklist/?page_size=2", **headers).json()
    second = client.get("/api/patients/worklist/?page_size=2&page=2", **headers).json()

    assert first["count"] == 3  # the gap-free patient is not counted
    rows = first["results"] + second["results"]
    assert [r["patient_id"] for r in rows] == [str(three.id), str(two.id), str(one.id)]
    assert {r["code"] for r in rows[0]["reasons"]} == {"no_recent_reading", "no_risk_history", "no_lead_clinician"}
    assert {r["code"] for r in rows[1]["reasons"]} == {"no_recent_reading", "no_lead_clinician"}
    assert rows[1]["reasons"][0]["days"] == 10
    assert {r["code"] for r in rows[2]["reasons"]} == {"no_risk_history"}


# -- catalogues page like every other list -----------------------------------------


def test_clinical_tags_use_the_standard_envelope(client, auth, make_hospital):
    hospital = make_hospital("Catalogue Hospital")
    for i in range(3):
        ClinicalTag.objects.create(organization=hospital.org, name=f"Tag {i}")
    body = client.get("/api/clinical-tags/?page_size=2", **auth(hospital.admin.email)).json()
    assert set(body) >= {"count", "page", "page_size", "total_pages", "next", "previous", "results"}
    assert body["count"] >= 3 and len(body["results"]) == 2
    default = client.get("/api/clinical-tags/", **auth(hospital.admin.email)).json()
    assert default["page_size"] == 200  # a picker reading only `results` still gets them all
