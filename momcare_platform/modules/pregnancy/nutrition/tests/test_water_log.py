"""Her water log (11 Dec 2026): drinks, a day's total, a cited reference.

API-level against real Postgres; nothing mocked."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.nutrition.models import WATER_DAY_MAX_ML, HydrationEntry
from momcare_platform.modules.pregnancy.nutrition.requirements import (
    WATER_DRINKS_ML_BREASTFEEDING,
    WATER_DRINKS_ML_PREGNANCY,
    WATER_DRINKS_ML_WOMEN,
)
from momcare_platform.modules.pregnancy.shared import local_today

pytestmark = pytest.mark.django_db

WATER = "/api/my-nutrition/water/"


def post(client, auth, body):
    return client.post(WATER, data=body, content_type="application/json", **auth)


def patch_(client, url, auth, body):
    return client.patch(url, data=body, content_type="application/json", **auth)


def drink(clinic, *, days_ago=0, amount=250, **extra):
    return HydrationEntry.objects.create(
        organization=clinic.patient.organization,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        log_date=local_today(clinic.pregnancy) - timedelta(days=days_ago),
        amount_ml=amount,
        logged_by=clinic.patient.user,
        **extra,
    )


def test_she_logs_drinks_and_sees_the_days_total_beside_a_cited_reference(client, clinic):
    first = post(client, clinic.mother_auth, {"amount_ml": 250})
    assert first.status_code == 201, first.content
    body = first.json()
    assert body["drink"] == "water" and body["amount_ml"] == 250 and body["editable"] is True
    assert body["sync_status"] == "created"
    assert post(client, clinic.mother_auth, {"amount_ml": 200, "drink": "lassi"}).status_code == 201

    day = client.get(WATER, **clinic.mother_auth).json()
    assert day["total_ml"] == 450 and [d["drink"] for d in day["drinks"]] == ["water", "lassi"]
    assert day["editable"] is True and day["reviewed_by_clinician"] is False
    ref = day["reference"]
    assert ref["drinks_ml"] == WATER_DRINKS_ML_PREGNANCY == 2300
    assert ref["applies_to"] == "pregnancy" and ref["sources"] == ["IOM_WATER", "WHO_WATER_2020"]
    assert "care team" in ref["note"]
    # The sources are served with the rest of the table, and nothing is scored.
    meta = client.get("/api/meta/nutrition-requirements/", **clinic.mother_auth).json()
    assert meta["water"]["scored"] is False and "IOM_WATER" in meta["sources"]
    score = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert score["status"] == "not_logged"


def test_amounts_and_kinds_are_checked(client, clinic):
    for bad in (
        {"amount_ml": 5},
        {"amount_ml": 2001},
        {"amount_ml": "a lot"},
        {},
        {"amount_ml": 250, "drink": "beer"},
    ):
        assert post(client, clinic.mother_auth, bad).status_code == 400, bad
    # A whole day above the guard is a typing slip (each drink itself is allowed).
    for _ in range(5):
        drink(clinic, amount=1800)
    room = WATER_DAY_MAX_ML - 5 * 1800
    over = post(client, clinic.mother_auth, {"amount_ml": room + 1})
    assert over.status_code == 400 and over.json()["code"] == "water_day_too_high"
    assert post(client, clinic.mother_auth, {"amount_ml": room}).status_code == 201
    # A change that would cross it is refused too.
    mine = client.get(WATER, **clinic.mother_auth).json()["drinks"][-1]
    bigger = patch_(client, f"{WATER}{mine['id']}/", clinic.mother_auth, {"amount_ml": room + 1})
    assert bigger.status_code == 400 and bigger.json()["code"] == "water_day_too_high"


def test_only_today_or_yesterday_can_be_written(client, clinic):
    today = local_today(clinic.pregnancy)
    assert (
        post(client, clinic.mother_auth, {"amount_ml": 250, "date": str(today - timedelta(days=1))}).status_code == 201
    )
    old = post(client, clinic.mother_auth, {"amount_ml": 250, "date": str(today - timedelta(days=2))})
    assert old.status_code == 400 and old.json()["code"] == "day_not_editable"
    assert (
        post(client, clinic.mother_auth, {"amount_ml": 250, "date": str(today + timedelta(days=1))}).status_code == 400
    )

    entry = drink(clinic, days_ago=2)
    url = f"{WATER}{entry.pk}/"
    assert client.get(url, **clinic.mother_auth).json()["editable"] is False
    assert patch_(client, url, clinic.mother_auth, {"amount_ml": 300}).status_code == 400
    assert client.delete(url, **clinic.mother_auth).status_code == 400
    listed = client.get(WATER, {"date": str(today - timedelta(days=2))}, **clinic.mother_auth).json()
    assert listed["editable"] is False and listed["drinks"][0]["editable"] is False


def test_she_changes_and_removes_a_drink_and_the_row_stays(client, clinic):
    entry = post(client, clinic.mother_auth, {"amount_ml": 250}).json()
    url = f"{WATER}{entry['id']}/"
    changed = patch_(client, url, clinic.mother_auth, {"amount_ml": 300, "drink": "milk"})
    assert changed.status_code == 200 and changed.json()["amount_ml"] == 300 and changed.json()["drink"] == "milk"
    assert patch_(client, url, clinic.mother_auth, {}).status_code == 400
    assert client.delete(url, **clinic.mother_auth).status_code == 204
    assert client.get(url, **clinic.mother_auth).status_code == 404
    assert client.get(WATER, **clinic.mother_auth).json()["total_ml"] == 0
    row = HydrationEntry.objects.get(pk=entry["id"])
    assert row.is_deleted and row.deleted_at is not None


def test_a_replayed_client_id_is_the_stored_drink_never_a_second_one(client, clinic):
    cid = str(uuid.uuid4())
    first = post(client, clinic.mother_auth, {"amount_ml": 250, "client_id": cid})
    again = post(client, clinic.mother_auth, {"amount_ml": 250, "client_id": cid})
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"] and again.json()["sync_status"] == "duplicate"
    assert HydrationEntry.objects.filter(client_id=cid).count() == 1
    assert again.json()["removed"] is False
    # She removed it meanwhile: the replay still answers that drink, marked removed.
    client.delete(f"{WATER}{first.json()['id']}/", **clinic.mother_auth)
    gone = post(client, clinic.mother_auth, {"amount_ml": 250, "client_id": cid})
    assert gone.status_code == 200 and gone.json()["removed"] is True and gone.json()["editable"] is False
    assert HydrationEntry.objects.filter(client_id=cid).count() == 1
    # A phone that was offline for days replays a drink whose day has closed:
    # still the stored drink, never a "day not editable" error.
    late = drink(clinic, days_ago=3, client_id=uuid.uuid4())
    old_day = str(local_today(clinic.pregnancy) - timedelta(days=3))
    replay = post(client, clinic.mother_auth, {"amount_ml": 250, "date": old_day, "client_id": str(late.client_id)})
    assert replay.status_code == 200 and replay.json()["id"] == str(late.pk)
    # The same id from another woman is her own drink.
    other = post(client, clinic.neighbour_auth, {"amount_ml": 250, "client_id": cid})
    assert other.status_code == 201 and other.json()["id"] != first.json()["id"]


def test_her_water_log_is_hers_alone(client, clinic):
    entry = post(client, clinic.mother_auth, {"amount_ml": 250}).json()
    url = f"{WATER}{entry['id']}/"
    assert client.get(url, **clinic.neighbour_auth).status_code == 404
    assert patch_(client, url, clinic.neighbour_auth, {"amount_ml": 300}).status_code == 404
    assert client.delete(url, **clinic.other_mother_auth).status_code == 404
    assert client.get(WATER, **clinic.neighbour_auth).json()["drinks"] == []
    assert client.get(f"{WATER}not-a-uuid/", **clinic.mother_auth).status_code == 404
    # Staff never use her endpoints.
    assert client.get(url, **clinic.provider_auth).status_code == 403
    assert post(client, clinic.provider_auth, {"amount_ml": 250}).status_code == 403


def test_logging_water_needs_her_enrolled_pregnancy(client, auth):
    User.objects.create_user(
        email="unenrolled@water.test",
        password=MOTHER_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    her = auth("unenrolled@water.test", MOTHER_PASSWORD)
    response = post(client, her, {"amount_ml": 250})
    assert response.status_code == 403 and response.json()["code"] == "enrolment_required"
    assert client.get(WATER, **her).status_code == 403
    assert client.get(f"{WATER}days/", **her).status_code == 403


def test_her_daily_totals_newest_first(client, clinic):
    drink(clinic, amount=250)
    drink(clinic, amount=500, days_ago=1)
    drink(clinic, amount=300, days_ago=3, is_deleted=True, deleted_at=timezone.now())
    body = client.get(f"{WATER}days/", **clinic.mother_auth).json()
    assert len(body["days"]) == 7
    assert [d["total_ml"] for d in body["days"][:4]] == [250, 500, 0, 0]
    assert body["days"][0]["drinks"] == 1 and body["reference"]["drinks_ml"] == 2300
    assert (
        client.get(f"{WATER}days/", {"from": "2026-01-01", "to": "2026-03-01"}, **clinic.mother_auth).status_code
        == 400
    )


def _birth(clinic, *outcomes):
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn  # noqa: PLC0415

    birth = BirthRecord.objects.create(
        organization=clinic.patient.organization,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        delivered_at=timezone.now() - timedelta(days=2),
        place="this_facility",
        mode="spontaneous_vaginal",
        recorded_by=clinic.provider,
    )
    for order, outcome in enumerate(outcomes, start=1):
        Newborn.objects.create(
            organization=clinic.patient.organization,
            pregnancy=clinic.pregnancy,
            birth_record=birth,
            order=order,
            outcome=outcome,
        )
    return birth


def _pnc_visit(clinic, days_ago, feeding):
    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    ClinicalVisit.objects.create(
        organization=clinic.patient.organization,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        location=clinic.location,
        kind=ClinicalVisit.KIND_PNC,
        visited_at=timezone.now() - timedelta(days=days_ago, hours=1),
        breastfeeding=feeding,
        recorded_by=clinic.provider,
    )


def _ref(client, clinic):
    return client.get(WATER, **clinic.mother_auth).json()["reference"]


@pytest.mark.parametrize("feeding", ["exclusive_breastfeeding", "mixed"])
def test_the_breastfeeding_reference_needs_a_clinician_to_have_recorded_breastfeeding(client, clinic, feeding):
    _birth(clinic, "live_birth")
    # A live birth alone is not enough: the general reference until a visit says so.
    assert _ref(client, clinic)["applies_to"] == "women"
    _pnc_visit(clinic, 1, feeding)
    ref = _ref(client, clinic)
    assert ref["drinks_ml"] == WATER_DRINKS_ML_BREASTFEEDING == 3100 and ref["applies_to"] == "breastfeeding"
    assert ref["note"].startswith("If you are breastfeeding.")


@pytest.mark.parametrize("outcomes", [("fresh_stillbirth",), ("macerated_stillbirth",), ("early_neonatal_death",), ()])
def test_when_no_baby_lives_she_never_reads_a_breastfeeding_line(client, clinic, outcomes):
    # 11 Dec 2026 review: a bereaved mother gets the general women's reference,
    # even if a visit's feeding answer was filled in by mistake.
    _birth(clinic, *outcomes)
    _pnc_visit(clinic, 1, "exclusive_breastfeeding")
    for url in (WATER, f"{WATER}days/"):
        ref = client.get(url, **clinic.mother_auth).json()["reference"]
        assert ref["drinks_ml"] == WATER_DRINKS_ML_WOMEN == 2200 and ref["applies_to"] == "women"
        assert "breastfeed" not in str(ref).lower() and "baby" not in str(ref).lower()
    staff = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-log/", **clinic.provider_auth).json()
    assert staff["water_reference"]["applies_to"] == "women"


def test_the_latest_feeding_answer_decides(client, clinic):
    _birth(clinic, "live_birth", "fresh_stillbirth")  # twins: one lives
    _pnc_visit(clinic, 2, "exclusive_breastfeeding")
    assert _ref(client, clinic)["applies_to"] == "breastfeeding"
    _pnc_visit(clinic, 1, "not_breastfeeding")
    assert _ref(client, clinic)["applies_to"] == "women"
    _pnc_visit(clinic, 0, "")  # a later visit that did not ask keeps the last answer
    assert _ref(client, clinic)["applies_to"] == "women"


def test_kidney_disease_on_her_record_hides_the_number(client, clinic):
    clinic.pregnancy.chronic_kidney_disease = "yes"
    clinic.pregnancy.save(update_fields=["chronic_kidney_disease", "updated_at"])
    ref = client.get(WATER, **clinic.mother_auth).json()["reference"]
    assert ref["drinks_ml"] is None and ref["reason"] == "ask_care_team"
    staff = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-log/", **clinic.provider_auth).json()
    assert staff["water_reference"]["drinks_ml"] is None


def test_staff_see_her_daily_water_in_the_food_log_scoped_to_their_hospital(client, clinic):
    drink(clinic, amount=250)
    drink(clinic, amount=250, drink="tea_coffee")
    drink(clinic, amount=400, days_ago=1)
    drink(clinic, amount=999, is_deleted=True, deleted_at=timezone.now())
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-log/"
    body = client.get(url, **clinic.nurse_auth).json()
    assert body["days"][0]["water"] == {"total_ml": 500, "drinks": 2}
    assert body["days"][1]["water"] == {"total_ml": 400, "drinks": 1}
    assert body["days"][2]["water"] == {"total_ml": 0, "drinks": 0}
    assert body["water_reference"]["drinks_ml"] == 2300
    # Water never changes the food score.
    assert body["days_logged"] == 0 and body["days"][0]["score"] is None
    assert client.get(url, **clinic.other_auth).status_code == 404


def test_the_staff_log_and_her_day_take_a_fixed_number_of_queries(client, clinic):
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-log/"

    def counts():
        with CaptureQueriesContext(connection) as staff:
            assert client.get(url, **clinic.nurse_auth).status_code == 200
        with CaptureQueriesContext(connection) as hers:
            assert client.get(WATER, **clinic.mother_auth).status_code == 200
        with CaptureQueriesContext(connection) as days:
            assert client.get(f"{WATER}days/", **clinic.mother_auth).status_code == 200
        return len(staff), len(hers), len(days)

    drink(clinic)
    counts()  # warms the per-hospital caches (feature switches, status)
    one = counts()
    for days_ago in (0, 1, 2):
        drink(clinic, days_ago=days_ago)
    assert counts() == one


def test_her_water_log_is_in_her_data_export(client, clinic):
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    post(client, clinic.mother_auth, {"amount_ml": 250})
    removed = post(client, clinic.mother_auth, {"amount_ml": 300}).json()
    client.delete(f"{WATER}{removed['id']}/", **clinic.mother_auth)
    water_log = dict(build_sections(clinic.patient.user))["water_log"]
    assert isinstance(water_log, list)
    assert [(row["amount_ml"], row["drink"]) for row in water_log] == [(250, "water")]


@pytest.mark.parametrize(
    "url",
    [
        "/api/my-nutrition/water/days/?from=0001-01-01&to=0001-01-01",
        "/api/my-nutrition/scores/?from=0001-01-01&to=0001-01-01",
        "/api/my-nutrition/scores/?to=0001-01-03",
    ],
)
def test_dates_at_the_start_of_the_calendar_are_a_400_not_a_500(client, clinic, url):
    assert client.get(url, **clinic.mother_auth).status_code == 400


def test_staff_nutrition_log_dates_are_bounded(client, clinic):
    url = f"/api/pregnancies/{clinic.pregnancy.id}/nutrition-log/?to=0001-01-01"
    assert client.get(url, **clinic.provider_auth).status_code == 400
