"""Her app's companions (Phase 19, design P1-P3): the baby-movement log, the
contraction timer's sessions and the birth plan. The ``clinic`` fixture
(``modules/pregnancy/conftest.py``) gives two hospitals, her app account at
20 weeks, a neighbour at her hospital and a woman at the other one."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD, district, make_app_mother, make_ngo, punjab
from momcare_platform.core.patients import emergency_contacts
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.patients.services import create_pregnancy
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.companion import services
from momcare_platform.modules.pregnancy.companion.models import BirthPlan, ContractionSession, FetalMovementLog
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks, record_birth
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport

pytestmark = pytest.mark.django_db

MOVEMENTS = "/api/my-fetal-movements/"
CONTRACTIONS = "/api/my-contractions/"
PLAN = "/api/my-birth-plan/"


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def put(client, url, headers, body):
    return client.put(url, data=body, content_type="application/json", **headers)


def movement(pattern="as_usual", **extra):
    return {
        "client_id": str(uuid.uuid4()),
        "started_at": (timezone.now() - timedelta(minutes=40)).isoformat(),
        "duration_minutes": 30,
        "pattern": pattern,
        **extra,
    }


def contractions(n=3, *, every_seconds=300, lasting=55, start_minutes_ago=30):
    start = timezone.now() - timedelta(minutes=start_minutes_ago)
    return [
        {
            "start": (start + timedelta(seconds=i * every_seconds)).isoformat(),
            "end": (start + timedelta(seconds=i * every_seconds + lasting)).isoformat(),
        }
        for i in range(n)
    ]


# ── Baby-movement log (P1) ────────────────────────────────────────────────────


def test_a_reduced_movement_log_raises_exactly_one_high_symptom_alert(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    body = movement("less_than_usual", movements_counted=4, note="Quieter since this morning")
    response = post(client, MOVEMENTS, clinic.mother_auth, body)
    assert response.status_code == 201, response.content
    data = response.json()
    assert data["sync_status"] == "created" and data["reported_as_danger_sign"] is True
    assert data["advice"]["en"].startswith("Contact your maternity unit now. Do not wait until tomorrow.")
    assert data["advice"]["ur"]
    assert data["hospital_phone"] == clinic.a.org.phone
    # Never judged: her count is stored and shown back, nothing compares it.
    assert data["movements_counted"] == 4 and "kick" not in str(data).lower()

    alerts = Alert.objects.filter(pregnancy=clinic.pregnancy)
    assert alerts.count() == 1
    alert = alerts.get()
    assert (alert.source, alert.level) == (Alert.SOURCE_SYMPTOM, Alert.LEVEL_HIGH)
    report = SymptomReport.objects.get(pregnancy=clinic.pregnancy)
    assert report.signs == ["reduced_fetal_movement"] and "baby-movement log" in report.note
    assert FetalMovementLog.objects.get().symptom_report_id == report.pk

    # The same offline log replayed: the stored row, nothing filed again.
    replay = post(client, MOVEMENTS, clinic.mother_auth, body)
    assert replay.status_code == 200 and replay.json()["sync_status"] == "duplicate"
    assert replay.json()["id"] == data["id"]
    assert FetalMovementLog.objects.count() == 1 and SymptomReport.objects.count() == 1
    assert Alert.objects.filter(pregnancy=clinic.pregnancy).count() == 1

    # "None" on another log: filed too, folded into the one live symptom alert.
    second = post(client, MOVEMENTS, clinic.mother_auth, movement("none"))
    assert second.status_code == 201 and second.json()["reported_as_danger_sign"] is True
    assert SymptomReport.objects.count() == 2
    assert Alert.objects.filter(pregnancy=clinic.pregnancy, status__in=Alert.LIVE_STATUSES).count() == 1


def test_movements_as_usual_file_nothing(client, clinic):
    at_weeks(clinic.pregnancy, 32)
    response = post(client, MOVEMENTS, clinic.mother_auth, movement("as_usual", movements_counted=12))
    assert response.status_code == 201, response.content
    assert response.json()["reported_as_danger_sign"] is False
    assert response.json()["hospital_phone"] is None
    assert not SymptomReport.objects.exists() and not Alert.objects.filter(pregnancy=clinic.pregnancy).exists()
    listed = client.get(MOVEMENTS, **clinic.mother_auth).json()
    assert listed["count"] == 1 and listed["results"][0]["pattern"] == "as_usual"


def test_the_log_starts_at_24_weeks_and_ends_at_the_birth(client, clinic):
    at_weeks(clinic.pregnancy, 23, 6)
    early = post(client, MOVEMENTS, clinic.mother_auth, movement("less_than_usual"))
    assert early.status_code == 409 and early.json()["code"] == "too_early"
    assert early.json()["report_danger_sign"] == "/api/my-symptoms/"
    assert not FetalMovementLog.objects.exists() and not SymptomReport.objects.exists()
    # 24+1 today: the session (40 minutes ago) is at 24 weeks even just after
    # midnight -- gestation is counted on the day the session started.
    at_weeks(clinic.pregnancy, 24, 1)
    assert post(client, MOVEMENTS, clinic.mother_auth, movement()).status_code == 201

    record_birth(client, clinic)
    after = post(client, MOVEMENTS, clinic.mother_auth, movement())
    assert after.status_code == 409 and after.json()["code"] == "postnatal_phase"
    assert post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": contractions()}).json()["code"] == (
        "postnatal_phase"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"pattern": "fewer"},
        {"pattern": None},
        {"kicks": 10},
        # Callables, read when the test runs: a value computed at collection was
        # no longer in the future when a slow suite reached it.
        {"started_at": lambda: (timezone.now() + timedelta(hours=1)).isoformat()},
        {"started_at": lambda: (timezone.now() - timedelta(days=31)).isoformat()},
        {"movements_counted": 1001},
        {"duration_minutes": 0},
        {"client_id": "not-a-uuid"},
        {"note": "x" * 501},
    ],
)
def test_bad_movement_logs_are_refused(client, clinic, change):
    at_weeks(clinic.pregnancy, 30)
    body = {**movement(), **{k: v() if callable(v) else v for k, v in change.items()}}
    body = {k: v for k, v in body.items() if v is not None}
    response = post(client, MOVEMENTS, clinic.mother_auth, body)
    assert response.status_code == 400, response.content
    assert not FetalMovementLog.objects.exists()


def test_enrolment_required_and_her_own_rows_only(client, clinic, auth):
    make_app_mother("waiting@mother.test")
    waiting = auth("waiting@mother.test", MOTHER_PASSWORD)
    refused = post(client, MOVEMENTS, waiting, movement())
    assert refused.status_code == 403 and refused.json()["code"] == "enrolment_required"
    assert client.get(MOVEMENTS, **waiting).json()["count"] == 0

    at_weeks(clinic.pregnancy, 30)
    assert post(client, MOVEMENTS, clinic.mother_auth, movement()).status_code == 201
    assert client.get(MOVEMENTS, **clinic.neighbour_auth).json()["count"] == 0
    assert client.get(MOVEMENTS, **clinic.other_mother_auth).json()["count"] == 0


def test_staff_read_her_log_and_another_hospital_gets_404(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    post(client, MOVEMENTS, clinic.mother_auth, movement("less_than_usual"))
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/fetal-movements/"
    body = client.get(url, **clinic.nurse_auth).json()
    assert body["count"] == 1
    row = body["results"][0]
    assert row["alert_id"] and row["symptom_report_id"] and "advice" not in row
    assert client.get(url, **clinic.other_provider_auth).status_code == 404
    assert client.get(url, **clinic.other_auth).status_code == 404
    # Her app never reads the staff route.
    assert client.get(url, **clinic.mother_auth).status_code in (403, 404)


# ── Contraction sessions (P2) ─────────────────────────────────────────────────


def test_a_session_is_arithmetic_only_and_raises_nothing(client, clinic):
    at_weeks(clinic.pregnancy, 39)
    body = {"client_id": str(uuid.uuid4()), "contractions": contractions(4, every_seconds=300, lasting=60)}
    response = post(client, CONTRACTIONS, clinic.mother_auth, body)
    assert response.status_code == 201, response.content
    data = response.json()
    numbers = data["numbers"]
    assert numbers["count"] == 4
    assert numbers["durations_seconds"] == [60, 60, 60, 60]
    assert numbers["intervals_seconds"] == [300, 300, 300]
    assert numbers["average_interval_seconds"] == 300 and numbers["average_duration_seconds"] == 60
    # No verdict from a number; at 39 weeks no preterm text.
    assert data["advice"] is None and data["before_37_weeks"] is False
    assert "go to hospital" not in str(numbers).lower()
    assert not Alert.objects.filter(pregnancy=clinic.pregnancy).exists()
    replay = post(client, CONTRACTIONS, clinic.mother_auth, body)
    assert replay.status_code == 200 and replay.json()["sync_status"] == "duplicate"
    assert ContractionSession.objects.count() == 1


def test_before_37_weeks_the_sourced_contact_now_text_whatever_the_numbers(client, clinic):
    at_weeks(clinic.pregnancy, 33)
    response = post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": contractions(2, every_seconds=1200)})
    assert response.status_code == 201
    advice = response.json()["advice"]
    assert advice["en"].startswith("You are less than 37 weeks pregnant") and advice["source"]
    assert response.json()["hospital_phone"] == clinic.a.org.phone


@pytest.mark.parametrize(
    ("items", "code"),
    [
        ([], None),
        ([{"start": "2026-12-01T10:00:00+00:00"}], "invalid_contraction"),
        (
            [{"start": "2026-12-03T10:00:00+00:00", "end": "2026-12-03T09:59:00+00:00"}],
            "implausible_duration",
        ),
        ("overlap", "overlapping"),
        ("long", "implausible_duration"),
        ("naive", "invalid_time"),
        ("future", "invalid_time"),
        ("impossible", "invalid_time"),
    ],
)
def test_bad_sessions_are_refused(client, clinic, items, code):
    at_weeks(clinic.pregnancy, 38)
    now = timezone.now()
    if items == "overlap":
        items = [
            {"start": (now - timedelta(minutes=10)).isoformat(), "end": (now - timedelta(minutes=9)).isoformat()},
            {
                "start": (now - timedelta(minutes=9, seconds=30)).isoformat(),
                "end": (now - timedelta(minutes=8)).isoformat(),
            },
        ]
    elif items == "long":
        items = [
            {"start": (now - timedelta(minutes=30)).isoformat(), "end": (now - timedelta(minutes=10)).isoformat()}
        ]
    elif items == "naive":
        items = [{"start": "2026-12-03T10:00:00", "end": "2026-12-03T10:01:00"}]
    elif items == "impossible":  # well formed, no such day: parse_datetime raised a 500
        items = [{"start": "2026-02-30T10:00:00+05:00", "end": "2026-02-30T10:01:00+05:00"}]
    elif items == "future":
        items = [
            {"start": (now + timedelta(hours=1)).isoformat(), "end": (now + timedelta(hours=1, minutes=1)).isoformat()}
        ]
    response = post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": items})
    assert response.status_code == 400, response.content
    if code:
        assert response.json()["code"] == code
    assert not ContractionSession.objects.exists()


def test_staff_read_her_sessions_and_another_hospital_gets_404(client, clinic):
    at_weeks(clinic.pregnancy, 38)
    post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": contractions()})
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/contraction-sessions/"
    body = client.get(url, **clinic.provider_auth).json()
    assert body["count"] == 1 and body["results"][0]["numbers"]["count"] == 3
    assert client.get(url, **clinic.other_provider_auth).status_code == 404


# ── Birth plan (P3) ───────────────────────────────────────────────────────────


def plan_body(**extra):
    body = {
        "planned_place": "other_facility",
        "planned_facility_name": "Lady Willingdon Hospital",
        "attendant": "midwife",
        "transport": "hired_vehicle",
        "transport_contact_name": "Imran",
        "transport_contact_phone": "03001112233",
        "money_set_aside": "partly",
        "blood_donor_name": "Kashif",
        "blood_donor_phone": "03004445566",
        "companion_name": "Ammi",
        "companion_phone": "03007778899",
        "items_ready": ["maternal_record", "baby_cloths"],
        "danger_signs_read": True,
        "other_arrangements": "My sister will look after the children.",
    }
    body.update(extra)
    return body


def test_her_plan_written_read_by_her_care_team_and_reviewed(client, clinic):
    empty = client.get(PLAN, **clinic.mother_auth).json()
    assert empty["exists"] is False and len(empty["items"]) == 7
    contact = emergency_contacts.create_contact(
        clinic.patient, {"name": "Bilal", "relation": "Husband", "phone": "03001234567"}
    )
    created = put(client, PLAN, clinic.mother_auth, plan_body(emergency_contact_ids=[str(contact.pk)]))
    assert created.status_code == 201, created.content
    data = created.json()
    assert data["attached_to_pregnancy"] is True and data["danger_signs_read"] is True
    assert data["emergency_contacts"] == [{"name": "Bilal", "relation": "Husband", "phone": "03001234567"}]
    assert {i["code"] for i in data["items_missing"]} >= {"id_document", "phone_charged"}
    assert data["money_set_aside"] == "partly" and "amount" not in str(data)
    assert data["ambulance_cover"] is None  # no district known for her: unknown, never "no"
    plan = BirthPlan.objects.get()
    assert plan.pregnancy_id == clinic.pregnancy.pk and plan.organization_id == clinic.a.org.pk

    staff_url = f"/api/pregnancies/{clinic.pregnancy.pk}/birth-plan/"
    staff = client.get(staff_url, **clinic.nurse_auth).json()
    assert staff["planned_facility_name"] == "Lady Willingdon Hospital" and staff["reviewed"] is False
    # Reviewing is a clinician's: the administrator reads only.
    assert post(client, staff_url + "review/", clinic.admin_auth, {"note": "x"}).status_code == 403
    reviewed = post(client, staff_url + "review/", clinic.provider_auth, {"note": "Discussed transport."})
    assert reviewed.status_code == 200 and reviewed.json()["reviewed"] is True
    assert reviewed.json()["changed_since_review"] is False
    assert client.get(PLAN, **clinic.mother_auth).json()["review_note"] == "Discussed transport."

    # Her later change shows as changed since the review; PUT replaces the plan.
    again = put(client, PLAN, clinic.mother_auth, {"planned_place": "not_decided"})
    assert again.status_code == 200
    assert again.json()["changed_since_review"] is True and again.json()["companion_name"] == ""
    assert again.json()["danger_signs_read"] is False and BirthPlan.objects.count() == 1

    # Another hospital: 404; a hospital admin of hers reads it.
    assert client.get(staff_url, **clinic.other_provider_auth).status_code == 404
    assert client.get(staff_url, **clinic.admin_auth).status_code == 200


def test_staff_see_404_until_she_writes_one(client, clinic):
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/birth-plan/"
    response = client.get(url, **clinic.provider_auth)
    assert response.status_code == 404 and response.json()["code"] == "no_birth_plan"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"planned_place": "momcare_hospital"}, "planned_organization"),
        ({"planned_place": "momcare_hospital", "planned_organization": str(uuid.uuid4())}, "planned_organization"),
        ({"planned_place": "other_facility"}, "planned_facility_name"),
        ({"items_ready": ["gold"]}, "items_ready"),
        ({"blood_donor_phone": "call me"}, "blood_donor_phone"),
        ({"money_set_aside": "5000"}, "money_set_aside"),
        ({"emergency_contact_ids": [str(uuid.uuid4())]}, "emergency_contact_ids"),
        ({"blood_group": "O+"}, "blood_group"),
    ],
)
def test_bad_plans_are_refused(client, clinic, body, field):
    response = put(client, PLAN, clinic.mother_auth, body)
    assert response.status_code == 400, response.content
    assert field in response.json()
    assert not BirthPlan.objects.exists()


def test_a_planned_momcare_hospital_keeps_its_name_and_another_womans_contact_is_refused(client, clinic):
    response = put(
        client,
        PLAN,
        clinic.mother_auth,
        {"planned_place": "momcare_hospital", "planned_organization": str(clinic.b.org.pk)},
    )
    assert response.status_code == 201 and response.json()["planned_facility_name"] == clinic.b.org.name
    theirs = emergency_contacts.create_contact(
        clinic.neighbour, {"name": "Other", "relation": "Sister", "phone": "03009998877"}
    )
    refused = put(client, PLAN, clinic.mother_auth, {"emergency_contact_ids": [str(theirs.pk)]})
    assert refused.status_code == 400 and refused.json()["code"] == "unknown_contact"


def test_a_draft_before_enrolment_joins_her_pregnancy_when_one_is_opened(client, clinic, auth):
    # She wrote it with no hospital at all: no tenant can see it.
    user = make_app_mother("draft@mother.test")
    headers = auth("draft@mother.test", MOTHER_PASSWORD)
    assert put(client, PLAN, headers, plan_body()).status_code == 201
    with bypass_rls():
        draft = BirthPlan.objects.get(user=user)
    assert draft.organization_id is None and draft.pregnancy_id is None
    assert client.get(PLAN, **headers).json()["attached_to_pregnancy"] is False

    # Her current pregnancy ends; she drafts for the next; staff open it.
    pregnancy = clinic.pregnancy
    put(client, PLAN, clinic.mother_auth, plan_body())
    Pregnancy.objects.filter(pk=pregnancy.pk).update(status=Pregnancy.STATUS_DELIVERED)
    assert put(client, PLAN, clinic.mother_auth, plan_body(companion_name="Baji")).status_code == 201
    new = create_pregnancy(patient=clinic.patient, data={"lmp": timezone.now().date() - timedelta(weeks=10)})
    with bypass_rls():
        attached = BirthPlan.objects.get(pregnancy=new)
        assert attached.companion_name == "Baji" and attached.organization_id == clinic.a.org.pk
        assert (
            BirthPlan.objects.get(pregnancy=pregnancy).companion_name == "Ammi"
        )  # the old one stays with its episode


def test_ambulance_cover_says_yes_only_where_a_verified_ngo_covers_her_district(client, auth):
    user = make_app_mother("covered@mother.test")
    user.admin1, user.admin2, user.country_code = punjab(), district("Lahore"), "PK"
    user.save(update_fields=["admin1", "admin2", "country_code", "updated_at"])
    headers = auth("covered@mother.test", MOTHER_PASSWORD)
    assert put(client, PLAN, headers, plan_body()).json()["ambulance_cover"] is False
    make_ngo("Edhi Response", band_code="EDH", areas=[(punjab(), None)])
    body = client.get(PLAN, **headers).json()
    assert body["ambulance_cover"] is True
    # Only a yes/no: no NGO name or number leaves.
    assert "Edhi" not in str(body)


def test_enrolment_from_her_join_request_attaches_her_draft(clinic):
    user = make_app_mother("joining@mother.test")
    with bypass_rls():
        BirthPlan.objects.create(user=user, companion_name="Khala", edited_at=timezone.now())
    from momcare_platform.core.patients.models import PatientJoinRequest  # noqa: PLC0415
    from momcare_platform.core.patients.services import onboard_from_join_request  # noqa: PLC0415

    join_request = PatientJoinRequest.objects.create(user=user, organization=clinic.a.org, status="pending")
    patient = onboard_from_join_request(
        join_request=join_request,
        organization=clinic.a.org,
        patient_data={"first_name": "Ayesha", "last_name": "Bibi", "date_of_birth": "1995-01-01"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=12)},
        decided_by=clinic.a.admin,
    )
    with bypass_rls():
        plan = BirthPlan.objects.get(user=user)
    assert plan.pregnancy_id == patient.current_pregnancy.pk and plan.organization_id == clinic.a.org.pk


def test_meta_guidance_is_sourced_and_has_no_count_limit(client, clinic):
    movements = client.get("/api/meta/fetal-movement-guidance/", **clinic.mother_auth).json()
    assert movements["kick_count_limit"] is None and movements["log_from_weeks"] == 24
    assert any("B.2.1" in s for s in movements["sources"]) and movements["reduced_advice"]["ur"]
    labour = client.get("/api/meta/labour-guidance/", **clinic.mother_auth).json()
    assert labour["preterm_before_weeks"] == 37 and labour["links"]["sos"] == "/api/my-emergency/sos/"
    assert "no conclusion" in labour["numbers_note"]


def test_her_data_export_holds_the_three_companions(client, clinic):
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    at_weeks(clinic.pregnancy, 33)
    post(client, MOVEMENTS, clinic.mother_auth, movement())
    post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": contractions()})
    put(client, PLAN, clinic.mother_auth, plan_body())
    user = clinic.patient.user
    with bypass_rls():
        sections: dict[str, Any] = dict(build_sections(user))
    assert len(sections["fetal_movements"]) == 1 and sections["fetal_movements"][0]["pattern"] == "as_usual"
    assert sections["contraction_sessions"][0]["numbers"]["count"] == 3
    assert sections["birth_plans"][0]["companion_name"] == "Ammi"
    assert sections["family_access"] == []


def test_the_list_query_count_is_fixed(client, clinic):
    from django.db import connection  # noqa: PLC0415
    from django.test.utils import CaptureQueriesContext  # noqa: PLC0415

    at_weeks(clinic.pregnancy, 30)
    staff_url = f"/api/pregnancies/{clinic.pregnancy.pk}/fetal-movements/"

    def counts():
        out = []
        for url, headers in (
            (staff_url, clinic.nurse_auth),
            (MOVEMENTS, clinic.mother_auth),
            (CONTRACTIONS, clinic.mother_auth),
        ):
            with CaptureQueriesContext(connection) as ctx:
                assert client.get(url, **headers).status_code == 200
            out.append(len(ctx.captured_queries))
        return out

    post(client, MOVEMENTS, clinic.mother_auth, movement("less_than_usual"))
    post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": contractions()})
    one = counts()
    for _ in range(3):
        post(client, MOVEMENTS, clinic.mother_auth, movement("less_than_usual"))
        post(client, CONTRACTIONS, clinic.mother_auth, {"contractions": contractions()})
    assert counts() == one, "a list must not query per row"


def test_services_refuse_an_ended_pregnancy(clinic):
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status=Pregnancy.STATUS_DELIVERED)
    clinic.pregnancy.refresh_from_db()
    with pytest.raises(services.CompanionError) as exc:
        services.log_movements(
            clinic.pregnancy,
            {"started_at": timezone.now(), "pattern": "as_usual"},
            by=clinic.patient.user,
        )
    assert exc.value.code == "pregnancy_not_active"


def test_the_antenatal_card_names_her_planned_place_of_birth(client, clinic):
    from momcare_platform.modules.pregnancy.reports.models import PatientPrintout  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reports.printouts import antenatal_card  # noqa: PLC0415

    printout = PatientPrintout.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        kind="antenatal_card",
        requested_by=clinic.provider,
    )
    lines, _tables = antenatal_card(printout)
    assert "Birth plan: not written yet (she writes it in the MomCare app)." in lines
    put(client, PLAN, clinic.mother_auth, plan_body())
    lines, _tables = antenatal_card(printout)
    assert (
        "Birth plan: planned place of birth Another health facility: Lady Willingdon Hospital (not yet reviewed)."
        in lines
    )


def test_gestation_is_counted_on_her_local_day_not_the_servers_utc_one(clinic):
    """01:00 in Lahore is still yesterday in UTC: a session in her first hour of
    24+0 weeks was counted at 23+6 and refused as too early."""
    from datetime import UTC, date, datetime  # noqa: PLC0415

    from momcare_platform.core.common.obstetrics import calculate_gestational_age  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.companion.services import gestational_age_at  # noqa: PLC0415

    clinic.location.timezone = "Asia/Karachi"
    clinic.location.save(update_fields=["timezone"])
    pregnancy = type(clinic.pregnancy).objects.select_related("patient__location").get(pk=clinic.pregnancy.pk)
    moment = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)  # 12 Dec, 01:00 in Lahore

    assert gestational_age_at(pregnancy, moment) == calculate_gestational_age(pregnancy.edd, date(2026, 12, 12))
