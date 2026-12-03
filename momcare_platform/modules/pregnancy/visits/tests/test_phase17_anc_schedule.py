"""The WHO contact schedule through the API (Phase 17, design C1): the staff
and her views, the checklist on the visit, the ``anc_contact_overdue`` care
activity (its SQL agrees with the schedule on every boundary), dashboard
count, feature switch and fixed query counts."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.visits import schedule, services
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit

pytestmark = pytest.mark.django_db


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def patch(client, url, headers, body):
    return client.patch(url, data=body, content_type="application/json", **headers)


def place(pregnancy, *, ga_days: int, booked_days_ago: int = 300) -> None:
    """Put her at ``ga_days`` of gestation today, first seen ``booked_days_ago``."""
    today = timezone.localdate()
    Pregnancy.objects.filter(pk=pregnancy.pk).update(
        edd=today + timedelta(days=280 - ga_days),
        lmp=None,
        created_at=timezone.now() - timedelta(days=booked_days_ago),
    )
    pregnancy.refresh_from_db()


def add_visit(pregnancy, by, *, number: int | None, days_ago: int, **fields) -> ClinicalVisit:
    patient = pregnancy.patient
    return ClinicalVisit.objects.create(
        organization_id=patient.organization_id,
        patient=patient,
        pregnancy=pregnancy,
        location_id=patient.location_id,
        visited_at=timezone.now() - timedelta(days=days_ago),
        contact_number=number,
        recorded_by=by,
        **fields,
    )


def schedule_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/anc-schedule/"


def switch_off(org, key: str) -> None:
    ModuleRegistry.objects.create(organization=org, module_key=key, display_name=key, is_active=False)


# ── The SQL care activity agrees with the schedule ───────────────────────────


def _edges() -> list[int]:
    days = set()
    for window in schedule.WINDOWS:
        for edge in (window.due_from, window.due_until, window.missed_from or 0):
            days |= {edge - 1, edge, edge + 1}
    return sorted(d for d in days if 0 <= d <= 320)


def test_the_care_activity_sql_agrees_with_the_schedule_on_every_boundary(clinic):
    pregnancy = clinic.pregnancy
    today = timezone.localdate()
    base = Pregnancy.objects.filter(pk=pregnancy.pk)
    checked = 0
    for ga in _edges():
        for booked_days_ago in (0, 6, 300):
            for held in ((), (1,), (3,), (2, 4)):
                ClinicalVisit.objects.filter(pregnancy=pregnancy).delete()
                place(pregnancy, ga_days=ga, booked_days_ago=booked_days_ago)
                for number in held:
                    add_visit(pregnancy, clinic.provider, number=number, days_ago=booked_days_ago)
                rows = services.contact_rows(pregnancy, services.anc_visits(pregnancy), today=today)
                python_says = any(row["status"] == schedule.OVERDUE for row in rows)
                sql_says = services.pregnancies_with_overdue_contact(base, today=today).exists()
                assert python_says == sql_says, (ga, booked_days_ago, held, [r["status"] for r in rows])
                checked += 1
    assert checked > 200


# ── Staff view ───────────────────────────────────────────────────────────────


def test_staff_schedule_shows_status_measurements_and_checklist(client, clinic):
    # 28+3 weeks, first seen 15 weeks ago; contact 1 held at booking with a
    # BP and a checklist; contact 2 never held (missed); 3 overdue.
    place(clinic.pregnancy, ga_days=28 * 7 + 3, booked_days_ago=15 * 7)
    visit = post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/visits/",
        clinic.provider_auth,
        {
            "visited_at": (timezone.now() - timedelta(minutes=5)).isoformat(),
            "contact_number": 1,
            "weight_kg": "61",
            "vitals": {"systolic_bp": 118, "diastolic_bp": 76},
            "checklist": {"hb_test": "done", "tobacco_enquiry": "done", "ipv_enquiry": "declined"},
        },
    )
    assert visit.status_code == 201, visit.content
    assert visit.json()["checklist"] == {"hb_test": "done", "tobacco_enquiry": "done", "ipv_enquiry": "declined"}

    response = client.get(schedule_url(clinic.pregnancy), **clinic.nurse_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    statuses = {c["number"]: c["status"] for c in body["contacts"]}
    # Contact 1 is done (held, though late); 2 was seen past (a later contact is done).
    assert statuses[1] == "done" and statuses[2] == "missed" and statuses[3] == "overdue"
    assert statuses[4] == "due" and statuses[8] == "upcoming"
    first = body["contacts"][0]
    assert first["measurements"] == {"blood_pressure": True, "weight": True}
    recorded = {item["code"]: item["recorded"] for item in first["checklist"]}
    assert recorded["hb_test"] == "done" and recorded["ipv_enquiry"] == "declined"
    assert recorded["substance_use_enquiry"] is None  # expected here, not recorded
    assert body["booking_contact"] == 1
    assert body["next_contact"]["number"] == 3 and body["counts"]["overdue"] == 1
    assert body["gestational_age"]["weeks"] == 28 and "not WHO's" in body["rule"]
    summary = {item["code"]: item["done_at_contacts"] for item in body["checklist_summary"]}
    assert summary["hb_test"] == [1] and summary["urine_culture"] == []


def test_staff_schedule_tenancy_and_roles(client, clinic):
    assert client.get(schedule_url(clinic.pregnancy), **clinic.admin_auth).status_code == 200
    assert client.get(schedule_url(clinic.pregnancy), **clinic.other_auth).status_code == 404
    assert client.get(schedule_url(clinic.pregnancy), **clinic.other_provider_auth).status_code == 404
    assert client.get(schedule_url(clinic.pregnancy), **clinic.mother_auth).status_code == 403


# ── The checklist on a visit ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "checklist",
    [{"ifa_given": "done"}, {"hb_test": True}, {"hb_test": "yes"}, {"hb_test": "done", "made_up": "done"}],
)
def test_a_checklist_takes_only_known_codes_and_answers(client, clinic, checklist):
    response = post(
        client, f"/api/pregnancies/{clinic.pregnancy.pk}/visits/", clinic.provider_auth, {"checklist": checklist}
    )
    assert response.status_code == 400 and "checklist" in response.json()
    assert not ClinicalVisit.objects.filter(pregnancy=clinic.pregnancy).exists()


def test_the_checklist_is_corrected_within_24_hours_like_the_rest_of_the_visit(client, clinic):
    created = post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/visits/",
        clinic.provider_auth,
        {"checklist": {"hb_test": "not_done"}},
    ).json()
    response = patch(client, f"/api/visits/{created['id']}/", clinic.nurse_auth, {"checklist": {"hb_test": "done"}})
    assert response.status_code == 200, response.content
    assert response.json()["checklist"] == {"hb_test": "done"}
    ClinicalVisit.objects.filter(pk=created["id"]).update(created_at=timezone.now() - timedelta(hours=25))
    late = patch(client, f"/api/visits/{created['id']}/", clinic.nurse_auth, {"checklist": {"hb_test": "not_done"}})
    assert late.status_code == 409 and late.json()["code"] == "visit_locked"


# ── Her app ──────────────────────────────────────────────────────────────────


def test_her_schedule_is_plain_words_without_clinical_detail(client, clinic):
    place(clinic.pregnancy, ga_days=23 * 7, booked_days_ago=12 * 7)
    add_visit(clinic.pregnancy, clinic.provider, number=1, days_ago=12 * 7, notes="private")
    response = client.get("/api/my-anc-schedule/", **clinic.mother_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body) == {"edd", "gestational_age", "contacts", "next_contact", "note"}
    assert [c["number"] for c in body["contacts"]] == list(range(1, 9))
    for contact in body["contacts"]:
        assert set(contact) == {"number", "target_week", "target_date", "status", "label"}
        assert contact["label"]["en"] and contact["label"]["ur"]
    assert body["next_contact"]["number"] == 2 and body["next_contact"]["status"] == "overdue"
    assert "20 weeks" in body["next_contact"]["message"]["en"]
    # Her neighbour sees her own schedule, not this one.
    neighbour = client.get("/api/my-anc-schedule/", **clinic.neighbour_auth).json()
    assert neighbour["contacts"][0]["status"] != "done"


def test_her_schedule_needs_her_enrolment_and_staff_cannot_use_it(client, clinic, make_hospital):
    assert client.get("/api/my-anc-schedule/", **clinic.provider_auth).status_code == 403
    clinic.pregnancy.status = Pregnancy.STATUS_DELIVERED
    clinic.pregnancy.outcome_date = timezone.localdate()
    clinic.pregnancy.save()
    response = client.get("/api/my-anc-schedule/", **clinic.mother_auth)
    assert response.status_code == 403 and response.json()["code"] == "enrolment_required"


def test_her_home_shows_her_next_contact(client, clinic):
    place(clinic.pregnancy, ga_days=17 * 7, booked_days_ago=8 * 7)
    add_visit(clinic.pregnancy, clinic.provider, number=1, days_ago=8 * 7)
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert home["next_contact"]["number"] == 2 and home["next_contact"]["status"] == "due"
    switch_off(clinic.a.org, "antenatal_visits")
    assert client.get("/api/my-home/", **clinic.mother_auth).json()["next_contact"] is None
    assert client.get("/api/my-anc-schedule/", **clinic.mother_auth).status_code == 403


# ── Care activity and dashboard count ────────────────────────────────────────


def _overdue_world(clinic):
    """Her: contact 3 overdue. Neighbour: contact 3 done. Other hospital: overdue too."""
    place(clinic.pregnancy, ga_days=28 * 7 + 2, booked_days_ago=10 * 7)
    neighbour = clinic.neighbour.current_pregnancy
    place(neighbour, ga_days=28 * 7 + 2, booked_days_ago=10 * 7)
    add_visit(neighbour, clinic.provider, number=3, days_ago=14)
    place(clinic.other_patient.current_pregnancy, ga_days=28 * 7 + 2, booked_days_ago=10 * 7)


def test_anc_contact_overdue_care_activity_and_count(client, clinic):
    _overdue_world(clinic)
    listed = client.get("/api/patients/", {"care_activity": "anc_contact_overdue"}, **clinic.admin_auth).json()
    assert [row["id"] for row in listed["results"]] == [str(clinic.patient.pk)]
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()
    assert kpis["care_activities"]["anc_contact_overdue"] == 1
    # Seen today for contact 3: no longer overdue, on the list or the count.
    add_visit(clinic.pregnancy, clinic.provider, number=3, days_ago=0)
    assert (
        client.get("/api/patients/", {"care_activity": "anc_contact_overdue"}, **clinic.admin_auth).json()["count"]
        == 0
    )
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()
    assert kpis["care_activities"]["anc_contact_overdue"] == 0


def test_switched_off_the_care_activity_is_refused_and_its_count_is_absent(client, clinic):
    _overdue_world(clinic)
    switch_off(clinic.a.org, "antenatal_visits")
    refused = client.get("/api/patients/", {"care_activity": "anc_contact_overdue"}, **clinic.admin_auth)
    assert refused.status_code == 403 and refused.json()["code"] == "feature_disabled"
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()
    assert kpis["care_activities"]["anc_contact_overdue"] is None
    assert client.get(schedule_url(clinic.pregnancy), **clinic.admin_auth).status_code == 403
    # The other hospital is untouched by this hospital's switch.
    other = client.get("/api/patients/dashboard-kpis/", **clinic.other_auth).json()
    assert other["care_activities"]["anc_contact_overdue"] == 1


def _selects(client, url, headers, params=None) -> int:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(url, params or {}, **headers)
    assert response.status_code == 200, response.content
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))


def test_list_count_and_schedule_cost_a_fixed_number_of_queries(client, clinic):
    _overdue_world(clinic)
    params = {"care_activity": "anc_contact_overdue"}
    _selects(client, "/api/patients/", clinic.admin_auth, params)  # warm per-request caches
    list_before = _selects(client, "/api/patients/", clinic.admin_auth, params)
    kpis_before = _selects(client, "/api/patients/dashboard-kpis/", clinic.admin_auth)
    schedule_before = _selects(client, schedule_url(clinic.pregnancy), clinic.admin_auth)
    for n in range(3):
        mother = enrolled_mother(clinic.a.org, f"more{n}@clinic.test", first_name=f"More{n}")
        mother.refresh_from_db()
        place(mother.current_pregnancy, ga_days=28 * 7 + 2, booked_days_ago=10 * 7)
        add_visit(clinic.pregnancy, clinic.provider, number=None, days_ago=n + 1)
    assert _selects(client, "/api/patients/", clinic.admin_auth, params) == list_before
    assert _selects(client, "/api/patients/dashboard-kpis/", clinic.admin_auth) == kpis_before
    assert _selects(client, schedule_url(clinic.pregnancy), clinic.admin_auth) == schedule_before


def test_her_data_export_holds_her_schedule_as_her_app_shows_it(client, clinic):
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    add_visit(clinic.pregnancy, clinic.provider, number=2, days_ago=0, checklist={"hb_test": "done"})
    with bypass_rls():
        sections: dict[str, Any] = dict(build_sections(clinic.patient.user))
    rows = sections["anc_schedule"]
    assert [row["pregnancy_id"] for row in rows] == [clinic.pregnancy.pk]
    contacts = rows[0]["contacts"]
    assert contacts[1]["status"] == "done"
    assert all(set(c) == {"number", "target_week", "target_date", "status", "label"} for c in contacts)
