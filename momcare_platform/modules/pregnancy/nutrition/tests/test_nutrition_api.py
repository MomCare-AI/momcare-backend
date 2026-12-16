"""Her food log, food search, meal photos and the Nutrition Score (Phase 14, MC-020).

API-level against real Postgres; only FatSecret's HTTP is mocked."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import httpx
import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD, consent
from momcare_platform.core.media.tests.helpers import png_bytes, upload
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.nutrition import food_table, foods
from momcare_platform.modules.pregnancy.nutrition.models import MealEntry, MealPhoto
from momcare_platform.modules.pregnancy.shared import local_today
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db

ENTRIES = "/api/my-nutrition/entries/"
LENTILS = next(row for row in food_table.FOODS if row["code"] == "lentils_cooked")


def post(client, url, auth, body):
    return client.post(url, data=body, content_type="application/json", **auth)


def patch_(client, url, auth, body):
    return client.patch(url, data=body, content_type="application/json", **auth)


def log_lentils(client, clinic, *, servings=1, serving_id="m1", **extra):
    body = {
        "meal_slot": "lunch",
        "provider": "local",
        "food_id": "lentils_cooked",
        "serving_id": serving_id,
        "servings": servings,
        **extra,
    }
    return post(client, ENTRIES, clinic.mother_auth, body)


# ── Food search ───────────────────────────────────────────────────────────────


def test_without_a_fatsecret_key_search_uses_the_local_usda_table_and_says_so(client, clinic):
    response = client.get("/api/my-nutrition/foods/?q=dal", **clinic.mother_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["provider"] == "local"
    assert body["fallback_reason"] == "no_api_key"
    assert "Release 28" in body["source"]
    codes = [r["food_id"] for r in body["results"]]
    assert "lentils_cooked" in codes
    lentils = next(r for r in body["results"] if r["food_id"] == "lentils_cooked")
    # Per 100 g straight from SR28 #16070.
    hundred = next(s for s in lentils["servings"] if s["serving_id"] == "100g")
    assert hundred["nutrients"]["iron_mg"] == LENTILS["per_100g"]["iron_mg"] == 3.33
    assert client.get("/api/my-nutrition/foods/?q=d", **clinic.mother_auth).status_code == 400


def test_food_detail_and_unknown_food(client, clinic):
    ok = client.get("/api/my-nutrition/foods/local/roti_plain/", **clinic.mother_auth)
    assert ok.status_code == 200 and ok.json()["servings"][0]["serving_id"] == "100g"
    assert client.get("/api/my-nutrition/foods/local/nope/", **clinic.mother_auth).status_code == 404
    # FatSecret is not configured: it is not a provider at all.
    assert client.get("/api/my-nutrition/foods/fatsecret/123/", **clinic.mother_auth).status_code == 404


def test_food_search_is_for_her_app_only(client, clinic):
    assert client.get("/api/my-nutrition/foods/?q=dal", **clinic.provider_auth).status_code == 403


# ── FatSecret (external HTTP mocked) ─────────────────────────────────────────


def _resp(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    if status >= 400:
        response.raise_for_status.side_effect = httpx.HTTPStatusError("x", request=MagicMock(), response=response)
    else:
        response.raise_for_status.return_value = None
    return response


FS_SEARCH = {
    "foods": {
        "food": {
            "food_id": "4881",
            "food_name": "Daal",
            "food_description": "Per 1 cup - Calories: 230kcal | Fat: 1g | Carbs: 40g | Protein: 18g",
        }
    }
}
FS_FOOD = {
    "food": {
        "food_id": "4881",
        "food_name": "Daal",
        "servings": {
            "serving": [
                {
                    "serving_id": "11",
                    "serving_description": "1 cup",
                    "metric_serving_amount": "198.000",
                    "metric_serving_unit": "g",
                    "calories": "230",
                    "protein": "17.86",
                    "carbohydrate": "39.86",
                    "fat": "0.75",
                    "fiber": "15.6",
                    "sodium": "4",
                    "iron": "6.59",
                    # calcium missing: stays unknown, never 0
                }
            ]
        },
    }
}


@override_settings(FATSECRET_CLIENT_ID="client-id-x", FATSECRET_CLIENT_SECRET="super-secret-value")
def test_with_a_key_search_and_logging_use_fatsecret_and_never_return_the_secret(client, clinic):
    cache.delete(foods.TOKEN_CACHE_KEY)
    token = _resp({"access_token": "tok-abc", "expires_in": 86400})
    with (
        patch("httpx.post", return_value=token) as post_mock,
        patch("httpx.get", side_effect=[_resp(FS_SEARCH), _resp(FS_FOOD)]) as get_mock,
    ):
        search = client.get("/api/my-nutrition/foods/?q=daal", **clinic.mother_auth)
        created = post(
            client,
            ENTRIES,
            clinic.mother_auth,
            {"meal_slot": "dinner", "provider": "fatsecret", "food_id": "4881", "serving_id": "11", "servings": 2},
        )
    assert search.status_code == 200, search.content
    body = search.json()
    assert body["provider"] == "fatsecret" and body["fallback_reason"] is None
    # The INDB dishes lead; FatSecret's answer follows, asked in English ("daal" -> "lentils").
    assert body["results"][0]["provider"] == "pk_dishes" and body["dish_source"].startswith("Indian Nutrient Databank")
    fatsecret = [r for r in body["results"] if r["provider"] == "fatsecret"]
    assert [r["food_id"] for r in fatsecret] == ["4881"]  # a single object, read as a list
    assert fatsecret[0]["servings"] is None  # external search results carry no servings
    assert body["translated_query"] == "lentils"
    assert get_mock.call_args_list[0].kwargs["params"]["search_expression"] == "lentils"
    assert "super-secret-value" not in search.content.decode() and "tok-abc" not in search.content.decode()
    assert post_mock.call_count == 1  # the token was cached for the second call
    assert get_mock.call_args.kwargs["headers"]["Authorization"] == "Bearer tok-abc"
    assert created.status_code == 201, created.content
    entry = created.json()
    assert entry["provider"] == "fatsecret" and entry["nutrients"]["iron_mg"] == 13.18
    assert entry["nutrients"]["calcium_mg"] is None
    assert "super-secret-value" not in created.content.decode()


@override_settings(FATSECRET_CLIENT_ID="client-id-x", FATSECRET_CLIENT_SECRET="super-secret-value")
def test_a_failing_fatsecret_falls_back_to_the_local_table(client, clinic):
    cache.delete(foods.TOKEN_CACHE_KEY)
    with patch("httpx.post", side_effect=httpx.ConnectTimeout("down")):
        response = client.get("/api/my-nutrition/foods/?q=palak", **clinic.mother_auth)
    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "local" and body["fallback_reason"] == "provider_unavailable"
    assert any(r["food_id"] == "spinach_cooked" for r in body["results"])


# ── Her entries ───────────────────────────────────────────────────────────────


def test_she_logs_a_food_and_the_server_computes_the_nutrients(client, clinic):
    response = log_lentils(client, clinic, servings=2, nutrients={"iron_mg": 999})
    assert response.status_code == 201, response.content
    entry = response.json()
    grams = next(s["grams"] for s in LENTILS["servings"] if s["serving_id"] == "m1")  # 1 cup = 198 g
    expected_iron = round(round(LENTILS["per_100g"]["iron_mg"] * grams / 100, 2) * 2, 2)
    assert entry["nutrients"]["iron_mg"] == expected_iron  # never the 999 the app sent
    assert entry["source"] == "search" and entry["provider"] == "local" and entry["editable"] is True
    assert entry["date"] == str(local_today(clinic.pregnancy))
    row = MealEntry.objects.get(pk=entry["id"])
    assert row.organization_id == clinic.patient.organization_id

    listed = client.get(ENTRIES, **clinic.mother_auth).json()
    assert [e["id"] for e in listed["entries"]] == [entry["id"]]


def test_a_typed_food_has_unknown_nutrients(client, clinic):
    response = post(client, ENTRIES, clinic.mother_auth, {"meal_slot": "breakfast", "typed_name": "Halwa puri"})
    assert response.status_code == 201, response.content
    entry = response.json()
    assert entry["source"] == "typed" and entry["provider"] == "none"
    assert set(entry["nutrients"].values()) == {None} and entry["has_nutrients"] is False


def test_entry_validation(client, clinic):
    both = post(
        client,
        ENTRIES,
        clinic.mother_auth,
        {"meal_slot": "lunch", "typed_name": "x", "provider": "local", "food_id": "lentils_cooked"},
    )
    assert both.status_code == 400
    assert post(client, ENTRIES, clinic.mother_auth, {"meal_slot": "lunch"}).status_code == 400
    assert post(client, ENTRIES, clinic.mother_auth, {"meal_slot": "brunch", "typed_name": "x"}).status_code == 400
    unknown = post(client, ENTRIES, clinic.mother_auth, {"meal_slot": "lunch", "provider": "local", "food_id": "x"})
    assert unknown.status_code == 400 and unknown.json()["code"] == "food_not_found"
    bad_serving = log_lentils(client, clinic, serving_id="nope")
    assert bad_serving.status_code == 400
    assert log_lentils(client, clinic, servings=0).status_code == 400


def test_only_today_or_yesterday_can_be_written(client, clinic):
    today = local_today(clinic.pregnancy)
    assert log_lentils(client, clinic, date=str(today - timedelta(days=1))).status_code == 201
    old = log_lentils(client, clinic, date=str(today - timedelta(days=2)))
    assert old.status_code == 400 and old.json()["code"] == "day_not_editable"
    assert log_lentils(client, clinic, date=str(today + timedelta(days=1))).status_code == 400

    # An entry from two days ago (made directly) is read-only for her.
    entry = MealEntry.objects.create(
        organization=clinic.patient.organization,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        log_date=today - timedelta(days=2),
        meal_slot="lunch",
        source="typed",
        provider="none",
        food_name="Old",
        logged_by=clinic.patient.user,
    )
    url = f"{ENTRIES}{entry.pk}/"
    assert client.get(url, **clinic.mother_auth).json()["editable"] is False
    assert patch_(client, url, clinic.mother_auth, {"servings": 2}).status_code == 400
    assert client.delete(url, **clinic.mother_auth).status_code == 400


def test_she_changes_and_removes_an_entry(client, clinic):
    entry = log_lentils(client, clinic, servings=1).json()
    url = f"{ENTRIES}{entry['id']}/"
    changed = patch_(client, url, clinic.mother_auth, {"servings": 2, "meal_slot": "dinner"})
    assert changed.status_code == 200, changed.content
    assert changed.json()["meal_slot"] == "dinner"
    assert changed.json()["nutrients"]["protein_g"] == pytest.approx(entry["nutrients"]["protein_g"] * 2, abs=0.02)
    assert client.delete(url, **clinic.mother_auth).status_code == 204
    assert client.get(url, **clinic.mother_auth).status_code == 404
    assert MealEntry.objects.get(pk=entry["id"]).is_deleted  # never physically deleted
    assert client.get(ENTRIES, **clinic.mother_auth).json()["entries"] == []


def test_her_log_is_hers_alone(client, clinic):
    entry = log_lentils(client, clinic).json()
    url = f"{ENTRIES}{entry['id']}/"
    # Another woman at the same hospital, and one at another hospital: not found.
    assert client.get(url, **clinic.neighbour_auth).status_code == 404
    assert patch_(client, url, clinic.neighbour_auth, {"servings": 3}).status_code == 404
    assert client.delete(url, **clinic.other_mother_auth).status_code == 404
    assert client.get(ENTRIES, **clinic.neighbour_auth).json()["entries"] == []
    # Staff never use her endpoints.
    assert client.get(url, **clinic.provider_auth).status_code == 403


def test_logging_needs_her_enrolled_pregnancy(client, clinic, auth):
    User.objects.create_user(
        email="unenrolled@nutrition.test",
        password=MOTHER_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    her = auth("unenrolled@nutrition.test", MOTHER_PASSWORD)
    response = post(client, ENTRIES, her, {"meal_slot": "lunch", "typed_name": "Roti"})
    assert response.status_code == 403 and response.json()["code"] == "enrolment_required"
    assert client.get("/api/my-nutrition/score/", **her).status_code == 403
    # Search needs no record.
    assert client.get("/api/my-nutrition/foods/?q=roti", **her).status_code == 200


# ── Score ─────────────────────────────────────────────────────────────────────


def test_a_day_with_nothing_logged_has_no_score(client, clinic):
    body = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert body["status"] == "not_logged" and body["score"] is None
    assert body["reviewed_by_clinician"] is False


def test_her_score_is_plain_arithmetic_and_a_typed_food_never_raises_it(client, clinic):
    log_lentils(client, clinic, servings=1)
    first = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert first["status"] == "scored" and first["complete"] is True
    components = {c["nutrient"]: c for c in first["components"]}
    assert set(components) == {"protein_g", "iron_mg", "calcium_mg", "fibre_g", "carbohydrate_g"}
    expected = round(100 * sum(min(c["counted"] / c["target"], 1) for c in components.values()) / 5)
    assert first["score"] == expected
    assert "condition_evidence" not in first  # the evidence is for staff

    post(client, ENTRIES, clinic.mother_auth, {"meal_slot": "dinner", "typed_name": "Something unknown"})
    second = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert second["score"] == first["score"]  # unknown adds nothing...
    assert second["complete"] is False and second["entries_without_nutrients"] == 1  # ...and is said


def test_score_history(client, clinic):
    log_lentils(client, clinic)
    body = client.get("/api/my-nutrition/scores/", **clinic.mother_auth).json()
    assert len(body["days"]) == 7
    assert body["days"][0]["status"] == "scored" and body["days"][1]["status"] == "not_logged"
    too_long = client.get("/api/my-nutrition/scores/?from=2026-01-01&to=2026-03-01", **clinic.mother_auth)
    assert too_long.status_code == 400


def _reading(pregnancy, **values):
    return VitalReading.objects.create(
        pregnancy=pregnancy, source=VitalReading.SOURCE_MANUAL, recorded_at=timezone.now(), **values
    )


def test_anaemia_from_her_haemoglobin_doubles_iron(client, clinic):
    _reading(clinic.pregnancy, hemoglobin=9.4)
    log_lentils(client, clinic)
    body = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-score/", **clinic.provider_auth).json()
    assert body["conditions"] == ["anaemia"]
    assert body["condition_evidence"]["anaemia"]["value"] == 9.4
    iron = next(c for c in body["components"] if c["nutrient"] == "iron_mg")
    assert iron["weight"] == 2


def test_hypertension_adds_a_sodium_limit_that_is_only_ever_proven_exceeded(client, clinic):
    _reading(clinic.pregnancy, systolic_bp=150, diastolic_bp=95)
    log_lentils(client, clinic)  # lentils: almost no sodium
    body = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert body["conditions"] == ["hypertension"]
    sodium = next(c for c in body["components"] if c["nutrient"] == "sodium_mg")
    # Home salt is in no table: "under the limit" is not claimed, and not scored.
    assert sodium["status"] == "not_measurable" and sodium["in_score"] is False


def test_a_high_glucose_alone_is_not_diabetes(client, clinic):
    _reading(clinic.pregnancy, blood_glucose=190, glucose_context="random")
    body = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert body["conditions"] == []
    clinic.pregnancy.diabetes = "yes"
    clinic.pregnancy.save(update_fields=["diabetes", "updated_at"])
    body = client.get("/api/my-nutrition/score/", **clinic.mother_auth).json()
    assert body["conditions"] == ["diabetes"]


def test_requirements_reference_is_sourced(client, clinic):
    body = client.get("/api/meta/nutrition-requirements/", **clinic.mother_auth).json()
    assert body["reviewed_by_clinician"] is False
    assert {r["nutrient"] for r in body["base"]} == {"protein_g", "iron_mg", "calcium_mg", "fibre_g", "carbohydrate_g"}
    for req in body["base"]:
        assert req["sources"] and all(key in body["sources"] for key in req["sources"])


# ── Staff ─────────────────────────────────────────────────────────────────────


def test_staff_read_her_log_scoped_to_their_hospital(client, clinic):
    log_lentils(client, clinic)
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-log/"
    response = client.get(url, **clinic.nurse_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["days_logged"] == 1 and len(body["days"]) == 7
    assert body["days"][0]["entries"][0]["food_name"].startswith("Lentils")
    # Another hospital: 404, never 403. Her own app: 403 (staff only).
    assert client.get(url, **clinic.other_auth).status_code == 404
    assert client.get(url, **clinic.other_provider_auth).status_code == 404
    assert (
        client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/nutrition-score/", **clinic.other_auth).status_code == 404
    )
    assert client.get(url, **clinic.mother_auth).status_code == 403


# ── Meal photos ───────────────────────────────────────────────────────────────


PHOTOS = "/api/my-nutrition/photos/"


def send_photo(client, clinic, **extra):
    return client.post(PHOTOS, {"file": upload(png_bytes(text="plate")), **extra}, **clinic.mother_auth)


def test_the_default_engine_never_guesses(client, clinic):
    response = send_photo(client, clinic, meal_slot="lunch")
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["engine"] == "none" and body["suggestions"] == []
    assert "could not recognise" in body["message"]
    assert not MealEntry.objects.exists()  # nothing is logged before she confirms
    asset = MealPhoto.objects.get(pk=body["id"]).asset
    assert asset.category == MediaAsset.CATEGORY_MEAL_PHOTO and asset.attached_at is None and asset.expires_at


@override_settings(MOMCARE_MEAL_RECOGNITION_ENGINE="fake", MOMCARE_FAKE_MEAL_GUESSES=["lentils_cooked"])
def test_a_guess_is_only_a_suggestion_until_she_confirms_and_the_photo_is_kept_with_consent(client, clinic):
    consent(clinic.patient)
    body = send_photo(client, clinic).json()
    first = body["suggestions"][0]
    assert body["engine"] == "fake" and first["provider"] == "pk_dishes" and first["food_id"] == "ASC157"
    assert first["food_code"] is None  # food_code names the SR28 table only
    assert "Is this correct?" in body["message"]
    assert not MealEntry.objects.exists()

    confirm = post(
        client,
        f"{PHOTOS}{body['id']}/confirm/",
        clinic.mother_auth,
        {
            "meal_slot": "lunch",
            "items": [
                {"provider": "local", "food_id": "lentils_cooked", "serving_id": "m1"},
                {"typed_name": "Pickle"},
            ],
        },
    )
    assert confirm.status_code == 200, confirm.content
    out = confirm.json()
    assert out["status"] == "confirmed" and out["photo_kept"] is True
    assert [e["source"] for e in out["entries"]] == ["photo", "photo"]
    asset = MealPhoto.objects.get(pk=body["id"]).asset
    assert asset.attached_at is not None and asset.expires_at is None and asset.patient_id == clinic.patient.pk
    link = client.get(f"{PHOTOS}{body['id']}/file-link/", **clinic.mother_auth)
    assert link.status_code == 200 and "token=" in link.json()["url"]
    again = post(
        client,
        f"{PHOTOS}{body['id']}/confirm/",
        clinic.mother_auth,
        {"meal_slot": "lunch", "items": [{"typed_name": "x"}]},
    )
    assert again.status_code == 409


def test_without_consent_the_photo_bytes_go_on_confirm(client, clinic):
    body = send_photo(client, clinic).json()
    confirm = post(
        client,
        f"{PHOTOS}{body['id']}/confirm/",
        clinic.mother_auth,
        {"meal_slot": "dinner", "items": [{"typed_name": "Rice"}]},
    )
    assert confirm.status_code == 200 and confirm.json()["photo_kept"] is False
    asset = MealPhoto.objects.get(pk=body["id"]).asset
    assert asset.is_deleted and asset.blob_removed_at is not None
    assert client.get(f"{PHOTOS}{body['id']}/file-link/", **clinic.mother_auth).status_code == 404
    assert MealEntry.objects.filter(photo_id=body["id"]).count() == 1


def test_discarding_a_photo_removes_it_and_logs_nothing(client, clinic):
    body = send_photo(client, clinic).json()
    out = post(client, f"{PHOTOS}{body['id']}/discard/", clinic.mother_auth, {})
    assert out.status_code == 200 and out.json()["status"] == "discarded"
    assert MealPhoto.objects.get(pk=body["id"]).asset.blob_removed_at is not None
    assert not MealEntry.objects.exists()


def test_a_photo_is_hers_alone_and_checked_like_any_upload(client, clinic):
    body = send_photo(client, clinic).json()
    for who in (clinic.neighbour_auth, clinic.other_mother_auth):
        assert client.get(f"{PHOTOS}{body['id']}/", **who).status_code == 404
        assert post(client, f"{PHOTOS}{body['id']}/discard/", who, {}).status_code == 404
    bad = client.post(PHOTOS, {"file": upload(b"not an image", name="x.png")}, **clinic.mother_auth)
    assert bad.status_code == 400
    # An expired photo cannot be confirmed.
    photo = MealPhoto.objects.get(pk=body["id"])
    MediaAsset.objects.filter(pk=photo.asset_id).update(expires_at=timezone.now() - timedelta(minutes=1))
    expired = post(
        client,
        f"{PHOTOS}{body['id']}/confirm/",
        clinic.mother_auth,
        {"meal_slot": "lunch", "items": [{"typed_name": "x"}]},
    )
    assert expired.status_code == 409 and expired.json()["code"] == "photo_expired"


# ── Data export ──────────────────────────────────────────────────────────────


def test_her_food_log_is_in_her_data_export(clinic, client):
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    log_lentils(client, clinic)
    post(client, ENTRIES, clinic.mother_auth, {"meal_slot": "dinner", "typed_name": "Removed"})
    removed = MealEntry.objects.get(food_name="Removed")
    client.delete(f"{ENTRIES}{removed.pk}/", **clinic.mother_auth)
    sections = dict(build_sections(clinic.patient.user))
    food_log = sections["food_log"]
    assert isinstance(food_log, list)
    assert [row["food_name"] for row in food_log] == [LENTILS["name"]]


def test_a_replayed_client_id_answers_the_stored_entry_and_counts_the_food_once(client, clinic):
    """An offline retry of a food she logged counted it twice and raised her score."""
    import uuid  # noqa: PLC0415

    key = str(uuid.uuid4())
    first = log_lentils(client, clinic, client_id=key)
    assert first.status_code == 201 and first.json()["sync_status"] == "created"
    again = log_lentils(client, clinic, client_id=key)
    assert again.status_code == 200, again.content
    assert again.json()["sync_status"] == "duplicate" and again.json()["id"] == first.json()["id"]
    assert MealEntry.objects.filter(is_deleted=False).count() == 1
    # Another woman's identical id is her own entry.
    other = post(
        client,
        ENTRIES,
        clinic.neighbour_auth,
        {"meal_slot": "lunch", "provider": "local", "food_id": "lentils_cooked", "serving_id": "m1", "client_id": key},
    )
    assert other.status_code == 201


def test_a_second_confirm_from_a_stale_copy_of_the_photo_logs_nothing(client, clinic):
    """Two confirms at once (double tap, retry) both passed an unlocked status
    check on their own copy and wrote the meal twice."""
    from momcare_platform.modules.pregnancy.nutrition import services  # noqa: PLC0415

    consent(clinic.patient)  # the photo stays usable after the first confirm (no "expired" short cut)
    body = send_photo(client, clinic).json()
    first_copy = MealPhoto.objects.get(pk=body["id"])
    second_copy = MealPhoto.objects.get(pk=body["id"])
    services.confirm_photo(first_copy, by=clinic.patient.user, items=[{"typed_name": "Rice"}], meal_slot="dinner")

    with pytest.raises(services.NutritionError) as raised:
        services.confirm_photo(second_copy, by=clinic.patient.user, items=[{"typed_name": "Rice"}], meal_slot="dinner")
    assert raised.value.status == 409
    assert MealEntry.objects.filter(photo_id=body["id"]).count() == 1
    with pytest.raises(services.NutritionError):
        services.discard_photo(MealPhoto.objects.get(pk=body["id"]), by=clinic.patient.user)


def test_an_edit_racing_her_delete_never_brings_the_entry_back(client, clinic):
    """PATCH read the entry, her DELETE committed, then the PATCH's full save
    wrote is_deleted back: the entry she removed reappeared (12 Dec 2026)."""
    from momcare_platform.modules.pregnancy.nutrition import services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.nutrition.models import MealEntry  # noqa: PLC0415

    entry_id = log_lentils(client, clinic).json()["id"]
    stale = MealEntry.objects.get(pk=entry_id)
    assert client.delete(f"{ENTRIES}{entry_id}/", **clinic.mother_auth).status_code == 204

    with pytest.raises(services.NutritionError):
        services.update_entry(stale, {"note": "Edited after she removed it"})

    assert MealEntry.objects.get(pk=entry_id).is_deleted is True


def test_review_batch41_staff_never_see_a_meal_photo_she_has_not_confirmed(client, clinic):
    """Before she confirms, the photo carries her patient but is unattached:
    staff could list it, open it and delete it."""
    asset = MealPhoto.objects.get(pk=send_photo(client, clinic).json()["id"]).asset
    listed = client.get(f"/api/documents/?patient={clinic.patient.pk}", **clinic.provider_auth).json()
    assert str(asset.pk) not in {d["id"] for d in listed["results"]}
    assert client.get(f"/api/documents/{asset.pk}/file-link/", **clinic.provider_auth).status_code == 404
    assert client.delete(f"/api/documents/{asset.pk}/", **clinic.provider_auth).status_code == 404
    asset.refresh_from_db()
    assert not asset.is_deleted
