"""Postnatal care (Phase 18, design C3): the WHO postnatal contacts (every
window boundary, the SQL care activity agreeing with the rule), the postnatal
visit (its findings, each baby's check, family-planning counselling as a
record only), and postnatal and newborn danger signs."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.delivery import pnc_schedule, services
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.delivery.tests.conftest import post, record_birth
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment

pytestmark = pytest.mark.django_db

BIRTH = timezone.now().replace(microsecond=0)


def visits_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/visits/"


# ── The schedule rule (pure) ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (0, ["due", "upcoming", "upcoming", "upcoming"]),
        (23.9, ["due", "upcoming", "upcoming", "upcoming"]),
        (24, ["overdue", "upcoming", "upcoming", "upcoming"]),
        (47.9, ["overdue", "upcoming", "upcoming", "upcoming"]),
        (48, ["missed", "due", "upcoming", "upcoming"]),
        (71.9, ["missed", "due", "upcoming", "upcoming"]),
        (72, ["missed", "overdue", "upcoming", "upcoming"]),
        (7 * 24 - 0.1, ["missed", "overdue", "upcoming", "upcoming"]),
        (7 * 24, ["missed", "missed", "due", "upcoming"]),
        (15 * 24 - 0.1, ["missed", "missed", "due", "upcoming"]),
        (15 * 24, ["missed", "missed", "overdue", "upcoming"]),
        (35 * 24, ["missed", "missed", "missed", "due"]),
        (43 * 24 - 0.1, ["missed", "missed", "missed", "due"]),
        (43 * 24, ["missed", "missed", "missed", "overdue"]),
        (90 * 24, ["missed", "missed", "missed", "overdue"]),
    ],
)
def test_every_window_boundary(hours, expected):
    rows = pnc_schedule.contact_statuses(delivered_at=BIRTH, now=BIRTH + timedelta(hours=hours), held={})
    assert [r["status"] for r in rows] == expected


def test_done_later_done_and_ended():
    now = BIRTH + timedelta(hours=60)
    rows = pnc_schedule.contact_statuses(delivered_at=BIRTH, now=now, held={2: ["visit"]})
    assert [r["status"] for r in rows] == ["missed", "done", "upcoming", "upcoming"]
    ended = pnc_schedule.contact_statuses(delivered_at=BIRTH, now=now, held={1: ["v"]}, ended_at=now)
    assert [r["status"] for r in ended] == ["done", "not_applicable", "not_applicable", "not_applicable"]
    assert pnc_schedule.contact_statuses(delivered_at=None, now=now, held={}) == []


@pytest.mark.parametrize(
    ("hours", "number"),
    [(2, 1), (23, 1), (30, 1), (48, 2), (72, 2), (100, 2), (7 * 24, 3), (20 * 24, 3), (35 * 24, 4), (60 * 24, 4)],
)
def test_default_contact_number(hours, number):
    assert pnc_schedule.default_contact_number(BIRTH, BIRTH + timedelta(hours=hours)) == number


def test_the_care_activity_sql_agrees_with_the_rule(clinic):
    """Every boundary, with and without the contact held: the SQL says "due or
    overdue" exactly when the rule does."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    pregnancy = clinic.pregnancy
    BirthRecord.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=pregnancy,
        delivered_at=BIRTH,
        place="this_facility",
        mode="spontaneous_vaginal",
        recorded_by=clinic.provider,
    )
    hours_cases = [0, 23.9, 24, 47.9, 48, 71.9, 72, 167.9, 168, 359.9, 360, 840, 1031.9, 1032, 2000]
    checked = 0
    for held in ({}, {1: True}, {2: True}, {3: True}, {4: True}):
        ClinicalVisit.objects.filter(pregnancy=pregnancy).delete()
        for number in held:
            ClinicalVisit.objects.create(
                organization=clinic.a.org,
                patient=clinic.patient,
                pregnancy=pregnancy,
                location=clinic.location,
                kind=ClinicalVisit.KIND_PNC,
                visited_at=BIRTH + timedelta(hours=1),
                contact_number=number,
                recorded_by=clinic.provider,
            )
        for hours in hours_cases:
            now = BIRTH + timedelta(hours=hours)
            rows = pnc_schedule.contact_statuses(delivered_at=BIRTH, now=now, held={n: ["v"] for n in held})
            rule = any(r["status"] in ("due", "overdue") for r in rows)
            with bypass_rls():
                sql = services.pregnancies_with_pnc_contact_due(
                    Pregnancy.objects.filter(pk=pregnancy.pk), now=now
                ).exists()
            assert sql == rule, (held, hours, [r["status"] for r in rows])
            checked += 1
    assert checked == 75


# ── The postnatal visit ──────────────────────────────────────────────────────


def test_a_postnatal_visit_needs_a_birth_and_comes_after_it(client, clinic):
    body = {"kind": "pnc", "uterus": "well_contracted"}
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, body)
    assert response.status_code == 409 and response.json()["code"] == "no_birth_record"
    record_birth(client, clinic, hours_ago=30)
    early = {**body, "visited_at": (timezone.now() - timedelta(hours=40)).isoformat()}
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, early)
    assert response.status_code == 400 and response.json()["code"] == "before_birth"


def test_a_postnatal_visit_records_her_findings_babies_and_fp(client, clinic):
    record_birth(client, clinic, hours_ago=55)
    baby = Newborn.objects.get()
    body = {
        "kind": "pnc",
        "vitals": {"systolic_bp": 128, "diastolic_bp": 82},
        "weight_kg": "61.5",
        "uterus": "well_contracted",
        "lochia": "foul_smelling",
        "perineum": "healing",
        "breasts": "normal",
        "breastfeeding": "exclusive_breastfeeding",
        "mood": "concern",
        "fp_counselling_done": True,
        "fp_method_chosen": "lam",
        "newborn_checks": [
            {
                "newborn": str(baby.pk),
                "weight_g": 3050,
                "feeding": "well",
                "cord": "clean_dry",
                "jaundice": "none",
                "danger_signs_checked": True,
                "danger_signs_found": [],
            }
        ],
    }
    response = post(client, visits_url(clinic.pregnancy), clinic.nurse_auth, body)
    assert response.status_code == 201, response.content
    visit = response.json()
    assert visit["kind"] == "pnc" and visit["contact_number"] == 2  # 55 h after the birth
    assert visit["postnatal"]["hours_after_birth"] == 55 and visit["gestational_age"] is None
    assert visit["newborn_checks"][0]["order"] == 1 and visit["fp_method_chosen"] == "lam"
    codes = {f["code"] for f in visit["flags"]}
    assert {"lochia_foul_smelling", "mood_concern"} <= codes
    # Postnatal vitals: one reading, scored by the unchanged engine.
    assert RiskAssessment.objects.filter(pregnancy=clinic.pregnancy).count() == 1
    schedule = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/pnc-schedule/", **clinic.admin_auth).json()
    assert [c["status"] for c in schedule["contacts"]] == ["missed", "done", "upcoming", "upcoming"]
    assert schedule["contacts"][1]["visits"][0]["fp_method_chosen"] == "lam"
    assert schedule["phase"] == "postnatal" and "our rule" in schedule["rule"].lower()
    # Family planning is a record, never a prescription.
    from momcare_platform.modules.pregnancy.care_plans.models import CarePlanMedication  # noqa: PLC0415

    assert not CarePlanMedication.objects.exists()


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"fetal_movements": "felt"}, "fetal_movements"),
        ({"checklist": {"hb_test": "done"}}, "checklist"),
        ({"contact_number": 5}, "contact_number"),
        ({"fp_method_chosen": "implant"}, "fp_method_chosen"),
        ({"newborn_checks": [{"newborn": "00000000-0000-0000-0000-000000000000"}]}, "newborn_checks"),
        ({"newborn_checks": [{"newborn": "BABY", "jaundice": "orange"}]}, "newborn_checks"),
        ({"newborn_checks": [{"newborn": "BABY", "danger_signs_found": ["fever"]}]}, "newborn_checks"),
        ({"newborn_checks": [{"newborn": "BABY", "danger_signs_found": ["newborn_convulsions"]}]}, "newborn_checks"),
        ({"newborn_checks": [{"newborn": "BABY", "danger_signs_found": [{}]}]}, "newborn_checks"),  # was a 500
        ({"newborn_checks": [{"newborn": "BABY", "weight_g": 50}]}, "newborn_checks"),
    ],
)
def test_bad_postnatal_input_is_refused(client, clinic, change, field):
    record_birth(client, clinic, hours_ago=30)
    baby = str(Newborn.objects.get().pk)
    for check in change.get("newborn_checks", []):
        if check["newborn"] == "BABY":
            check["newborn"] = baby
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"kind": "pnc", **change})
    assert response.status_code == 400, response.content
    assert field in response.json()


def test_an_antenatal_visit_takes_no_postnatal_findings(client, clinic):
    response = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"lochia": "normal"})
    assert response.status_code == 400 and "lochia" in response.json()


def test_postnatal_visits_stay_open_when_antenatal_visits_are_switched_off(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    ModuleRegistry.objects.create(
        organization=clinic.a.org, module_key="antenatal_visits", display_name="x", is_active=False, reason="test"
    )
    created = post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"kind": "pnc", "mood": "no_concern"})
    assert created.status_code == 201, created.content
    listed = client.get(visits_url(clinic.pregnancy), {"kind": "pnc"}, **clinic.provider_auth)
    assert listed.status_code == 200 and listed.json()["count"] == 1
    assert client.get(f"/api/visits/{created.json()['id']}/", **clinic.provider_auth).status_code == 200
    assert client.get(visits_url(clinic.pregnancy), **clinic.provider_auth).json()["code"] == "feature_disabled"


def test_postnatal_contact_due_care_activity_and_count(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    params = {"care_activity": "postnatal_contact_due"}
    listed = client.get("/api/patients/", params, **clinic.admin_auth).json()
    assert [row["id"] for row in listed["results"]] == [str(clinic.patient.pk)]
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()
    assert kpis["care_activities"]["postnatal_contact_due"] == 1
    post(client, visits_url(clinic.pregnancy), clinic.provider_auth, {"kind": "pnc", "contact_number": 1})
    assert client.get("/api/patients/", params, **clinic.admin_auth).json()["count"] == 0

    def selects() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    selects()
    before = selects()
    neighbour = Patient.objects.get(pk=clinic.neighbour.pk)
    BirthRecord.objects.create(
        organization=clinic.a.org,
        patient=neighbour,
        pregnancy=neighbour.current_pregnancy,
        delivered_at=timezone.now() - timedelta(hours=10),
        place="home",
        mode="spontaneous_vaginal",
        recorded_by=clinic.provider,
    )
    assert selects() == before
    assert (
        client.get("/api/patients/dashboard-kpis/", **clinic.admin_auth).json()["care_activities"][
            "postnatal_contact_due"
        ]
        == 1
    )  # the neighbour, 10 h after her birth (contact 1 due)


# ── Postnatal and newborn danger signs ───────────────────────────────────────


def test_the_danger_sign_lists_by_phase(client, clinic):
    plain = client.get("/api/meta/danger-signs/", **clinic.mother_auth).json()
    assert plain["phase"] == "antenatal" and "reduced_fetal_movement" in {s["code"] for s in plain["signs"]}
    postnatal = client.get("/api/meta/danger-signs/", {"phase": "postnatal"}, **clinic.mother_auth).json()
    codes = {s["code"] for s in postnatal["signs"]}
    assert "heavy_bleeding_after_birth" in codes and "reduced_fetal_movement" not in codes and "convulsions" in codes
    newborn = client.get("/api/meta/danger-signs/", {"phase": "newborn"}, **clinic.mother_auth).json()
    assert all(s["code"].startswith("newborn_") for s in newborn["signs"])
    assert client.get("/api/meta/danger-signs/", {"phase": "later"}, **clinic.mother_auth).status_code == 400


def test_a_newborn_sign_raises_a_symptom_alert_on_her_pregnancy(client, clinic):
    # Before the birth a baby's sign is not hers to report.
    early = post(client, "/api/my-symptoms/", clinic.mother_auth, {"signs": ["newborn_not_feeding"]})
    assert early.status_code == 400 and early.json()["code"] == "sign_not_for_phase"
    record_birth(client, clinic, hours_ago=30)
    response = post(client, "/api/my-symptoms/", clinic.mother_auth, {"signs": ["newborn_not_feeding"]})
    assert response.status_code == 201, response.content
    assert response.json()["advice"]["en"].startswith("Take your baby to the hospital now")
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source="symptom")
    assert alert.level == "high" and alert.reason_text == "Newborn: Baby not feeding well, or has stopped feeding"
    # Her own postnatal sign joins the same live symptom alert.
    post(client, "/api/my-symptoms/", clinic.mother_auth, {"signs": ["breast_pain_redness"]})
    assert Alert.objects.filter(pregnancy=clinic.pregnancy, source="symptom").count() == 1
    # An antenatal-only sign is refused after the birth.
    late = post(client, "/api/my-symptoms/", clinic.mother_auth, {"signs": ["reduced_fetal_movement"]})
    assert late.status_code == 400 and late.json()["phase"] == "postnatal"
