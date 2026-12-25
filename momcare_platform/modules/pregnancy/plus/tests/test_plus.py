"""MomCare Plus: her plan, her daily amounts, and who may give it."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone

from momcare_platform.core.billing import plus
from momcare_platform.core.billing.models import PlusGrant
from momcare_platform.core.billing.tests.conftest import platform_admin, root  # noqa: F401
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.modules.pregnancy.assistant.tests import test_assistant as assistant
from momcare_platform.modules.pregnancy.nutrition.models import MealPhoto
from momcare_platform.modules.pregnancy.nutrition.tests import test_meal_recognition as meals

pytestmark = pytest.mark.django_db
PLAN = "/api/my-plan/"
ANSWER = "Fruit and vegetables."


def hospital_url(org):
    return f"/api/platform-admin/hospitals/{org.pk}/plus/"


def user_url(user):
    return f"/api/platform-admin/users/{user.pk}/plus/"


def put(client, url, auth, body=None):
    return client.put(url, data=body or {}, content_type="application/json", **auth)


def seen(photo_json=None):
    return patch(meals.CLIENT_POST, return_value=meals.ai_response(json.dumps(photo_json or meals.AI_ANSWER)))


def scans(client, clinic):
    return client.get(PLAN, **clinic.mother_auth).json()["today"]["meal_scan"]


# ── Her plan ──────────────────────────────────────────────────────────────────


def test_every_mother_starts_free_and_no_payment_is_offered(client, clinic):
    body = client.get(PLAN, **clinic.mother_auth).json()
    free = {"used": 0, "resets_at": None}
    assert body == {
        "plan": "free",
        "source": None,
        "ends_on": None,
        "today": {
            "assistant": {"limit": 3, "left": 3, **free},
            "meal_scan": {"limit": 1, "left": 1, **free},
        },
        "plans": {"free": {"assistant": 3, "meal_scan": 1}, "plus": {"assistant": 30, "meal_scan": 10}},
        "payments_available": False,
    }


def test_only_her_app_reads_a_plan(client, clinic, root):  # noqa: F811
    assert client.get(PLAN).status_code == 401
    assert client.get(PLAN, **clinic.admin_auth).status_code == 403
    assert client.get(PLAN, **root).status_code == 403


def test_plus_for_her_hospital_reaches_her_and_not_another_hospital(client, clinic, root, make_hospital):  # noqa: F811
    other = make_hospital("Other Plus Hospital")
    assert put(client, hospital_url(other.org), root).status_code == 200
    assert client.get(PLAN, **clinic.mother_auth).json()["plan"] == "free"

    given = put(client, hospital_url(clinic.a.org), root, {"note": "Pilot"})
    assert given.status_code == 200 and given.json()["active"] is True and given.json()["ends_on"] is None
    body = client.get(PLAN, **clinic.mother_auth).json()
    assert (body["plan"], body["source"]) == ("plus", "hospital")
    assert body["today"]["assistant"]["limit"] == 30 and body["today"]["meal_scan"]["limit"] == 10
    assert "Pilot" not in json.dumps(body)

    assert client.delete(hospital_url(clinic.a.org), **root).json()["active"] is False
    assert client.get(PLAN, **clinic.mother_auth).json()["plan"] == "free"


def test_her_own_plus_works_to_its_last_day_and_then_stops(client, clinic, root):  # noqa: F811
    today = timezone.now().date()
    her = clinic.patient.user
    assert put(client, user_url(her), root, {"ends_on": today.isoformat()}).status_code == 200
    body = client.get(PLAN, **clinic.mother_auth).json()
    assert (body["plan"], body["source"], body["ends_on"]) == ("plus", "personal", today.isoformat())
    PlusGrant.objects.update(ends_on=today - timedelta(days=1))
    assert client.get(PLAN, **clinic.mother_auth).json()["plan"] == "free"
    assert client.get(user_url(her), **root).json()["active"] is False
    # Given again: the same row, one open grant.
    assert put(client, user_url(her), root, {"ends_on": None}).json()["active"] is True
    assert PlusGrant.objects.count() == 1


def test_the_grant_that_lasts_longest_is_the_one_shown(clinic, platform_admin):  # noqa: F811
    day = timezone.now().date() + timedelta(days=5)
    plus.give(user=clinic.patient.user, ends_on=day, note="", by=platform_admin)
    plus.give(organization=clinic.a.org, ends_on=None, note="", by=platform_admin)
    status = plus.plus_for(clinic.patient.user)
    assert (status.source, status.ends_on) == ("hospital", None)


# ── The console ───────────────────────────────────────────────────────────────


def test_only_a_platform_admin_gives_plus(client, clinic):
    for auth in (clinic.admin_auth, clinic.mother_auth):
        for url in (hospital_url(clinic.a.org), user_url(clinic.patient.user)):
            assert put(client, url, auth).status_code == 403
            assert client.get(url, **auth).status_code == 403
            assert client.delete(url, **auth).status_code == 403
    assert not PlusGrant.objects.exists()


def test_what_the_console_refuses(client, clinic, root):  # noqa: F811
    staff = put(client, user_url(clinic.a.admin), root)
    assert staff.status_code == 400 and staff.json()["code"] == "not_a_patient"
    past = (timezone.now().date() - timedelta(days=1)).isoformat()
    assert "ends_on" in put(client, hospital_url(clinic.a.org), root, {"ends_on": past}).json()
    assert put(client, hospital_url(clinic.a.org), root, {"price": 5}).status_code == 400
    missing = "00000000-0000-0000-0000-000000000000"
    for kind in ("hospitals", "users"):
        assert put(client, f"/api/platform-admin/{kind}/{missing}/plus/", root).status_code == 404
    assert not PlusGrant.objects.exists()


def test_every_change_is_audited_and_ending_nothing_is_not(client, clinic, root):  # noqa: F811
    url = hospital_url(clinic.a.org)
    client.delete(url, **root)
    put(client, url, root)
    put(client, url, root, {"ends_on": (timezone.now().date() + timedelta(days=30)).isoformat()})
    client.delete(url, **root)
    rows = PlatformAuditLog.objects.filter(action__startswith="plus.").order_by("created_at")
    assert [row.action for row in rows] == ["plus.given", "plus.updated", "plus.ended"]
    assert {row.target_type for row in rows} == {"organization"}


def test_a_grant_is_for_a_hospital_or_a_person_and_only_one_is_open(clinic, platform_admin):  # noqa: F811
    by = {"granted_by": platform_admin, "changed_by": platform_admin}
    for whose in ({}, {"organization": clinic.a.org, "user": clinic.patient.user}):
        with pytest.raises(IntegrityError), transaction.atomic():
            PlusGrant.objects.create(**whose, **by)
    PlusGrant.objects.create(organization=clinic.a.org, **by)
    with pytest.raises(IntegrityError), transaction.atomic():
        PlusGrant.objects.create(organization=clinic.a.org, **by)


# ── Questions ─────────────────────────────────────────────────────────────────


def test_plus_lifts_her_questions_at_once_and_remembers_what_she_asked(client, clinic, root):  # noqa: F811
    assistant.consent(client, clinic.mother_auth)
    with patch(assistant.GENERATE, return_value=ANSWER):
        for _ in range(3):
            assert assistant.ask(client, clinic.mother_auth).status_code == 200
        assert assistant.ask(client, clinic.mother_auth).status_code == 429
        put(client, user_url(clinic.patient.user), root)
        assert assistant.ask(client, clinic.mother_auth).status_code == 200
        body = client.get(assistant.STATUS, **clinic.mother_auth).json()
        assert (body["plan"], body["daily_limit"], body["questions_left_today"]) == ("plus", 30, 26)
        client.delete(user_url(clinic.patient.user), **root)
        assert client.get(assistant.STATUS, **clinic.mother_auth).json()["questions_left_today"] == 0
        assert assistant.ask(client, clinic.mother_auth).status_code == 429


# ── Meal scans ────────────────────────────────────────────────────────────────


@meals.VISION
def test_the_second_scan_of_a_free_day_is_refused_and_nothing_is_stored(client, clinic, root):  # noqa: F811
    meals.allow_ai(clinic)
    with seen() as call:
        assert meals.send_photo(client, clinic).status_code == 201
        assert scans(client, clinic)["left"] == 0 and scans(client, clinic)["resets_at"]
        # Another mother of the same hospital keeps her own day.
        assert client.get(PLAN, **clinic.neighbour_auth).json()["today"]["meal_scan"]["left"] == 1
        response = meals.send_photo(client, clinic)
        assert response.status_code == 429 and call.call_count == 1
        body = response.json()
        assert (body["code"], body["feature"], body["limit"]) == ("daily_limit_reached", "meal_scan", 1)
        assert body["plus_limit"] == 10 and body["resets_at"]
        assert MealPhoto.objects.count() == 1
        put(client, hospital_url(clinic.a.org), root)
        assert meals.send_photo(client, clinic).status_code == 201
        assert scans(client, clinic) == {"limit": 10, "used": 2, "left": 8, "resets_at": None}


@meals.VISION
def test_her_scan_is_free_again_after_24_hours(client, clinic):
    meals.allow_ai(clinic)
    with seen():
        meals.send_photo(client, clinic)
        MealPhoto.objects.update(created_at=timezone.now() - timedelta(hours=24, minutes=1))
        assert meals.send_photo(client, clinic).status_code == 201


@meals.VISION
@pytest.mark.parametrize("answer", [meals.ai_response("not json"), meals.ai_response(json.dumps({"items": []}))])
def test_a_scan_that_gave_her_nothing_is_not_counted(client, clinic, answer):
    meals.allow_ai(clinic)
    with patch(meals.CLIENT_POST, return_value=answer):
        assert meals.send_photo(client, clinic).status_code == 201
    assert scans(client, clinic)["left"] == 1
    with seen():
        assert meals.send_photo(client, clinic).status_code == 201


@meals.VISION
def test_retrying_a_waiting_photo_cannot_pass_the_limit(client, clinic):
    waiting = meals.send_photo(client, clinic).json()
    assert waiting["analysis"]["status"] == "consent_required" and scans(client, clinic)["left"] == 1
    meals.allow_ai(clinic)
    with seen() as call:
        assert meals.send_photo(client, clinic).status_code == 201
        response = client.post(f"{meals.PHOTOS}{waiting['id']}/analyse/", **clinic.mother_auth)
        assert response.status_code == 429 and response.json()["code"] == "daily_limit_reached"
        assert call.call_count == 1
    assert client.get(f"{meals.PHOTOS}{waiting['id']}/", **clinic.mother_auth).json()["analysis"]["status"] == (
        "consent_required"
    )


@meals.VISION
def test_a_scan_lost_by_the_worker_stops_counting(client, clinic):
    meals.allow_ai(clinic)
    with seen():
        meals.send_photo(client, clinic)
    MealPhoto.objects.update(analysis_status="pending", analysis={})
    assert scans(client, clinic)["left"] == 0
    MealPhoto.objects.update(updated_at=timezone.now() - timedelta(minutes=16))
    assert scans(client, clinic)["left"] == 1


@meals.VISION
def test_typing_food_is_never_limited(client, clinic):
    meals.allow_ai(clinic)
    with seen():
        meals.send_photo(client, clinic)
    food = {"meal_slot": "lunch", "provider": "local", "food_id": "lentils_cooked", "serving_id": "m1", "servings": 1}
    for _ in range(3):
        response = meals.post(client, "/api/my-nutrition/entries/", clinic.mother_auth, food)
        assert response.status_code == 201, response.content


@override_settings(MOMCARE_MEAL_RECOGNITION_ENGINE="none")
def test_photos_nobody_looks_at_are_not_limited(client, clinic):
    for _ in range(3):
        assert meals.send_photo(client, clinic).status_code == 201
    assert scans(client, clinic)["used"] == 0
