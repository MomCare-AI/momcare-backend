"""Food search behind one small interface (Phase 14).

Three providers, one shape (``Food`` with ``Serving`` rows, nutrients per
serving; ``None`` = unknown, never 0):

- ``LocalFoodProvider`` -- a curated subset of USDA SR28 (``food_table.py``,
  generated from the USDA file by ``scripts/build_food_table.py``), searchable
  by English and everyday Urdu/Punjabi words (roti, dal, palak). Always there.
- ``FatSecretProvider`` -- the FatSecret Platform API, used only when both
  ``FATSECRET_CLIENT_ID`` and ``FATSECRET_CLIENT_SECRET`` are set (OAuth 2.0
  client credentials, scope ``basic``). Its token is cached, never logged and
  never returned. Any failure (network, quota, bad key, unexpected answer)
  falls back to the local table and the response says so
  (``provider: "local"``, ``fallback_reason``), so the app keeps working.
- ``UsdaFdcProvider`` -- USDA FoodData Central API v1, used only when
  ``USDA_FDC_API_KEY`` is set (a free api.data.gov key). Generic foods only
  (Foundation, SR Legacy, Survey (FNDDS)); nutrients mapped by FDC nutrient id
  from per-100 g values; servings = the food's gram-weighed portions plus
  100 g. The key travels in the ``X-Api-Key`` header (never in a URL httpx
  might log), is never logged and never returned. Answers are cached briefly
  to spare the hourly rate limit; a 429 pauses calls for a few minutes.

Order: FatSecret (if keyed) -> USDA FDC (if keyed) -> local table. The first
that answers with results wins; ``fallback_reason`` says why a later one did.

``provider_chain()`` picks; ``provider_named()`` resolves the provider an entry
names. The server always looks the food up again when she logs it: nutrient
numbers sent by the app are never trusted.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field

import httpx
from django.conf import settings
from django.core.cache import cache

from momcare_platform.modules.pregnancy.nutrition import food_table
from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS, MealEntry

logger = logging.getLogger(__name__)

MAX_RESULTS = 20


class ProviderUnavailable(RuntimeError):
    """The external provider could not answer; ``str(exc)`` is safe to log (no key)."""


@dataclass(frozen=True)
class Serving:
    serving_id: str
    description: str
    grams: float | None
    nutrients: dict  # per ONE serving; None = unknown

    def as_dict(self) -> dict:
        return {
            "serving_id": self.serving_id,
            "description": self.description,
            "grams": self.grams,
            "nutrients": self.nutrients,
        }


@dataclass(frozen=True)
class Food:
    provider: str
    food_id: str
    name: str
    description: str = ""
    servings: tuple[Serving, ...] = field(default_factory=tuple)

    def serving(self, serving_id: str | None) -> Serving | None:
        if not self.servings:
            return None
        if not serving_id:
            return self.servings[0]
        return next((s for s in self.servings if s.serving_id == serving_id), None)

    def as_dict(self, *, with_servings: bool = True) -> dict:
        body: dict = {
            "provider": self.provider,
            "food_id": self.food_id,
            "name": self.name,
            "description": self.description,
        }
        body["servings"] = [s.as_dict() for s in self.servings] if with_servings else None
        return body


# ── Local (USDA SR28) ─────────────────────────────────────────────────────────


def _scaled(per_100g: dict, grams: float) -> dict:
    return {
        key: (round(per_100g[key] * grams / 100.0, 2) if per_100g.get(key) is not None else None)
        for key in NUTRIENT_FIELDS
    }


def _local_food(row: dict) -> Food:
    servings = tuple(
        Serving(s["serving_id"], s["description"], s["grams"], _scaled(row["per_100g"], s["grams"]))
        for s in row["servings"]
    )
    return Food(
        provider=MealEntry.PROVIDER_LOCAL,
        food_id=row["code"],
        name=row["name"],
        description=f"USDA SR28 #{row['ndb_no']}",
        servings=servings,
    )


_LOCAL = {row["code"]: row for row in food_table.FOODS}


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


class LocalFoodProvider:
    name = MealEntry.PROVIDER_LOCAL

    def search(self, query: str) -> list[Food]:
        words = _words(query)
        if not words:
            return []
        scored = []
        for row in food_table.FOODS:
            haystack = set(_words(row["name"])) | {w for alias in row["aliases"] for w in _words(alias)}
            joined = " ".join([row["name"].lower(), *row["aliases"]])
            hits = sum(1 for w in words if w in haystack or any(h.startswith(w) for h in haystack))
            if hits == len(words) or query.lower().strip() in joined:
                # Exact alias / name word first, then prefix matches; name order breaks ties.
                exact = sum(1 for w in words if w in haystack)
                scored.append((-exact, row["name"], row))
        scored.sort(key=lambda t: (t[0], t[1]))
        return [_local_food(row) for _, _, row in scored[:MAX_RESULTS]]

    def get(self, food_id: str) -> Food | None:
        row = _LOCAL.get(food_id)
        return _local_food(row) if row else None


# ── FatSecret ────────────────────────────────────────────────────────────────

TOKEN_URL = "https://oauth.fatsecret.com/connect/token"
API_URL = "https://platform.fatsecret.com/rest/server.api"
TOKEN_CACHE_KEY = "nutrition:fatsecret:token"
TIMEOUT_SECONDS = 8.0

# FatSecret serving field -> our nutrient key. food.get.v4 gives sodium,
# calcium and iron in milligrams.
_FATSECRET_FIELDS = {
    "calories": "energy_kcal",
    "protein": "protein_g",
    "carbohydrate": "carbohydrate_g",
    "fat": "fat_g",
    "fiber": "fibre_g",
    "calcium": "calcium_mg",
    "iron": "iron_mg",
    "sodium": "sodium_mg",
}


def fatsecret_configured() -> bool:
    return bool(settings.FATSECRET_CLIENT_ID and settings.FATSECRET_CLIENT_SECRET)


def _num(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except TypeError, ValueError:
        return None


def _as_list(value) -> list:
    """FatSecret returns a single object instead of a one-item list."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


class FatSecretProvider:
    name = MealEntry.PROVIDER_FATSECRET

    def _token(self) -> str:
        token = cache.get(TOKEN_CACHE_KEY)
        if token:
            return token
        try:
            response = httpx.post(
                TOKEN_URL,
                data={"grant_type": "client_credentials", "scope": "basic"},
                auth=(settings.FATSECRET_CLIENT_ID, settings.FATSECRET_CLIENT_SECRET),
                timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            body = response.json()
            token = body["access_token"]
            lifetime = int(body.get("expires_in", 3600))
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            # The exception type only: an httpx error's text can carry the request.
            raise ProviderUnavailable(f"token request failed ({type(exc).__name__})") from None
        # Expire our copy a minute early so a request never carries a dying token.
        cache.set(TOKEN_CACHE_KEY, token, max(lifetime - 60, 60))
        return token

    def _call(self, params: dict) -> dict:
        token = self._token()
        try:
            response = httpx.get(
                API_URL,
                params={**params, "format": "json"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailable(f"API request failed ({type(exc).__name__})") from None
        if not isinstance(body, dict) or "error" in body:
            code = body.get("error", {}).get("code") if isinstance(body, dict) else None
            if code in (13, 14):  # invalid / expired token: drop ours so the next call asks again
                cache.delete(TOKEN_CACHE_KEY)
            raise ProviderUnavailable(f"API error {code}")
        return body

    def search(self, query: str) -> list[Food]:
        body = self._call({"method": "foods.search", "search_expression": query[:100], "max_results": MAX_RESULTS})
        foods = _as_list((body.get("foods") or {}).get("food"))
        out = []
        for item in foods:
            name = str(item.get("food_name", ""))[:200]
            if item.get("brand_name"):
                name = f"{name} ({item['brand_name']})"[:200]
            out.append(
                Food(
                    provider=self.name,
                    food_id=str(item.get("food_id", "")),
                    name=name,
                    description=str(item.get("food_description", ""))[:300],
                )
            )
        return [f for f in out if f.food_id and f.name]

    def get(self, food_id: str) -> Food | None:
        if not str(food_id).isdigit():
            return None
        body = self._call({"method": "food.get.v4", "food_id": food_id})
        item = body.get("food")
        if not isinstance(item, dict):
            return None
        servings = []
        for s in _as_list((item.get("servings") or {}).get("serving")):
            nutrients: dict[str, float | None] = dict.fromkeys(NUTRIENT_FIELDS)
            for source, key in _FATSECRET_FIELDS.items():
                nutrients[key] = _num(s.get(source))
            grams = _num(s.get("metric_serving_amount")) if s.get("metric_serving_unit") == "g" else None
            servings.append(
                Serving(str(s.get("serving_id", "")), str(s.get("serving_description", ""))[:120], grams, nutrients)
            )
        return Food(
            provider=self.name,
            food_id=str(item.get("food_id", food_id)),
            name=str(item.get("food_name", ""))[:200],
            servings=tuple(s for s in servings if s.serving_id),
        )


# ── USDA FoodData Central ────────────────────────────────────────────────────

FDC_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
FDC_FOOD_URL = "https://api.nal.usda.gov/fdc/v1/food/{fdc_id}"
FDC_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
# Generic foods only: branded products are label data per serving, a different
# shape and a much noisier search for "dal" or "rice".
FDC_DATA_TYPES = ["Foundation", "SR Legacy", "Survey (FNDDS)"]
FDC_SOURCE = "USDA FoodData Central (Foundation, SR Legacy, Survey (FNDDS)); public domain (CC0 1.0)"
FDC_SEARCH_CACHE_SECONDS = 6 * 3600
FDC_FOOD_CACHE_SECONDS = 24 * 3600
FDC_COOLDOWN_KEY = "nutrition:usda_fdc:cooldown"
FDC_COOLDOWN_SECONDS = 300

# Our nutrient key -> FDC nutrient ids in order of preference, with the unit
# the value must carry (a value in any other unit is ignored: unknown, never a
# wrong number). FDC nutrient table (nutrient.csv): 1008 Energy KCAL (SR #208),
# 2047/2048 Energy Atwater general/specific factors KCAL (Foundation foods often
# report only these), 1003 Protein G (203), 1005 Carbohydrate by difference G
# (205), 1050 Carbohydrate by summation G (205.2), 1004 Total lipid (fat) G
# (204), 1079 Fiber, total dietary G (291), 1087 Calcium MG (301), 1089 Iron MG
# (303), 1093 Sodium MG (307).
_FDC_NUTRIENTS: dict[str, tuple[tuple[int, ...], str]] = {
    "energy_kcal": ((1008, 2047, 2048), "kcal"),
    "protein_g": ((1003,), "g"),
    "carbohydrate_g": ((1005, 1050), "g"),
    "fat_g": ((1004,), "g"),
    "fibre_g": ((1079,), "g"),
    "calcium_mg": ((1087,), "mg"),
    "iron_mg": ((1089,), "mg"),
    "sodium_mg": ((1093,), "mg"),
}
# The abridged format names nutrients by their legacy number only.
_FDC_NUMBER_TO_ID = {
    "208": 1008, "957": 2047, "958": 2048, "203": 1003, "205": 1005, "205.2": 1050,
    "204": 1004, "291": 1079, "301": 1087, "303": 1089, "307": 1093,
}  # fmt: skip


def usda_fdc_configured() -> bool:
    return bool(settings.USDA_FDC_API_KEY)


def _fdc_per_100g(food_nutrients) -> dict:
    """FDC ``foodNutrients`` (search, full or abridged shape) -> our keys, per 100 g."""
    found: dict[int, float] = {}  # first value per nutrient id
    for row in food_nutrients if isinstance(food_nutrients, list) else []:
        if not isinstance(row, dict):
            continue
        nested = row.get("nutrient")
        nutrient: dict = nested if isinstance(nested, dict) else {}
        nid = row.get("nutrientId") or nutrient.get("id")
        if nid is None:
            nid = _FDC_NUMBER_TO_ID.get(str(row.get("nutrientNumber") or row.get("number") or nutrient.get("number")))
        try:
            nid = int(nid) if nid is not None else None
        except TypeError, ValueError:
            nid = None
        unit = str(row.get("unitName") or nutrient.get("unitName") or "").lower()
        value = _num(row["value"] if "value" in row else row.get("amount"))
        if nid in _FDC_UNIT_BY_ID and unit == _FDC_UNIT_BY_ID[nid] and value is not None and value >= 0:
            found.setdefault(nid, value)
    return {key: next((found[i] for i in ids if i in found), None) for key, (ids, _unit) in _FDC_NUTRIENTS.items()}


_FDC_UNIT_BY_ID = {nid: unit for ids, unit in _FDC_NUTRIENTS.values() for nid in ids}


def _portion_description(portion: dict) -> str:
    text = str(portion.get("portionDescription") or "").strip()
    if text and text.lower() != "quantity not specified":
        return text[:120]
    amount = _num(portion.get("amount"))
    measure = portion.get("measureUnit")
    unit: dict = measure if isinstance(measure, dict) else {}
    unit_name = str(unit.get("name") or "").strip()
    if unit_name.lower() in ("undetermined", ""):
        unit_name = ""
    parts = [f"{amount:g}" if amount else "", unit_name, str(portion.get("modifier") or "").strip()]
    return " ".join(p for p in parts if p)[:120]


def _fdc_food(fdc_id: str, name: str, data_type: str, per_100g: dict, portions: list) -> Food:
    servings = [Serving("100g", "100 g", 100.0, _scaled(per_100g, 100.0))]
    for portion in portions if isinstance(portions, list) else []:
        if not isinstance(portion, dict):
            continue
        grams = _num(portion.get("gramWeight"))
        description = _portion_description(portion)
        if not grams or grams <= 0 or portion.get("id") is None or not description:
            continue
        servings.append(Serving(f"p{portion['id']}", description, grams, _scaled(per_100g, grams)))
    return Food(
        provider=MealEntry.PROVIDER_USDA_FDC,
        food_id=fdc_id,
        name=name[:200],
        description=f"USDA FoodData Central #{fdc_id} ({data_type})",
        servings=tuple(servings),
    )


def _food_from_dict(body: dict) -> Food:
    return Food(
        provider=body["provider"],
        food_id=body["food_id"],
        name=body["name"],
        description=body["description"],
        servings=tuple(
            Serving(s["serving_id"], s["description"], s["grams"], s["nutrients"]) for s in body.get("servings") or []
        ),
    )


def _query_key(query: str) -> str:
    normal = " ".join(_words(query))
    return "nutrition:usda_fdc:search:" + hashlib.sha256(normal.encode()).hexdigest()


class UsdaFdcProvider:
    name = MealEntry.PROVIDER_USDA_FDC

    def _request(self, method: str, url: str, **kwargs) -> dict:
        if cache.get(FDC_COOLDOWN_KEY):
            raise ProviderUnavailable("rate limited (cooling down)")
        try:
            response = httpx.request(
                method,
                url,
                headers={"X-Api-Key": settings.USDA_FDC_API_KEY, "Accept": "application/json"},
                timeout=FDC_TIMEOUT,
                **kwargs,
            )
        except httpx.HTTPError as exc:
            # The exception type only: an httpx error's text can carry the request.
            raise ProviderUnavailable(f"request failed ({type(exc).__name__})") from None
        if response.status_code == 404:
            return {}
        if response.status_code == 429:
            # api.data.gov's hourly limit: stop asking for a while instead of
            # spending every search on a refusal.
            cache.set(FDC_COOLDOWN_KEY, True, FDC_COOLDOWN_SECONDS)
            raise ProviderUnavailable("rate limited (HTTP 429)")
        if response.status_code >= 400:
            raise ProviderUnavailable(f"HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise ProviderUnavailable("answer was not JSON") from None
        if not isinstance(body, dict):
            raise ProviderUnavailable("unexpected answer")
        return body

    def search(self, query: str) -> list[Food]:
        key = _query_key(query)
        cached = cache.get(key)
        if cached is not None:
            return [_food_from_dict(item) for item in cached]
        body = self._request(
            "POST",
            FDC_SEARCH_URL,
            json={"query": query[:100], "dataType": FDC_DATA_TYPES, "pageSize": MAX_RESULTS, "pageNumber": 1},
        )
        out = []
        for item in body.get("foods") or []:
            if not isinstance(item, dict) or not str(item.get("fdcId", "")).isdigit():
                continue
            if item.get("dataType") not in FDC_DATA_TYPES:
                continue  # the filter is ours too: never a branded label
            name = str(item.get("description") or "").strip()[:200]
            if name:
                fdc_id = str(item["fdcId"])
                out.append(Food(self.name, fdc_id, name, f"USDA FoodData Central #{fdc_id} ({item['dataType']})"))
        foods = out[:MAX_RESULTS]
        cache.set(key, [f.as_dict(with_servings=False) for f in foods], FDC_SEARCH_CACHE_SECONDS)
        return foods

    def get(self, food_id: str) -> Food | None:
        food_id = str(food_id)
        if not food_id.isdigit() or len(food_id) > 12:
            return None
        key = f"nutrition:usda_fdc:food:{food_id}"
        cached = cache.get(key)
        if cached is not None:
            return _food_from_dict(cached)
        body = self._request("GET", FDC_FOOD_URL.format(fdc_id=food_id), params={"format": "full"})
        if not body or body.get("dataType") not in FDC_DATA_TYPES:
            return None
        name = str(body.get("description") or "").strip()
        if not name:
            return None
        food = _fdc_food(
            str(body.get("fdcId") or food_id),
            name,
            str(body["dataType"]),
            _fdc_per_100g(body.get("foodNutrients")),
            body.get("foodPortions") or [],
        )
        cache.set(key, food.as_dict(), FDC_FOOD_CACHE_SECONDS)
        return food


# ── Choosing ─────────────────────────────────────────────────────────────────


def provider_chain() -> list:
    """The providers to ask, in order; the local table always last."""
    chain: list = []
    if fatsecret_configured():
        chain.append(FatSecretProvider())
    if usda_fdc_configured():
        chain.append(UsdaFdcProvider())
    chain.append(LocalFoodProvider())
    return chain


def get_provider():
    return provider_chain()[0]


def provider_named(name: str):
    if name == MealEntry.PROVIDER_LOCAL:
        return LocalFoodProvider()
    if name == MealEntry.PROVIDER_FATSECRET and fatsecret_configured():
        return FatSecretProvider()
    if name == MealEntry.PROVIDER_USDA_FDC and usda_fdc_configured():
        return UsdaFdcProvider()
    return None


_SOURCES = {
    MealEntry.PROVIDER_LOCAL: food_table.SOURCE,
    MealEntry.PROVIDER_FATSECRET: "FatSecret Platform API",
    MealEntry.PROVIDER_USDA_FDC: FDC_SOURCE,
}


def search(query: str) -> dict:
    """The search response body: results plus which provider answered.

    Each external provider is asked in turn; a failure or an empty answer
    moves on to the next, ending at the local table (which knows the everyday
    Urdu/Punjabi words no external table does). Never raises.
    """
    fallback_reason = ""
    chain = provider_chain()
    provider, results = chain[-1], []
    for provider in chain:
        try:
            results = provider.search(query)
        except ProviderUnavailable as exc:
            logger.warning("Food search provider %s unavailable: %s", provider.name, exc)
            fallback_reason = "provider_unavailable"
            continue
        if results or provider.name == MealEntry.PROVIDER_LOCAL:
            break
        fallback_reason = fallback_reason or "no_results"
    if provider.name == MealEntry.PROVIDER_LOCAL and len(chain) == 1:
        fallback_reason = "no_api_key"
    return {
        "provider": provider.name,
        "fallback_reason": fallback_reason or None,
        "source": _SOURCES[provider.name],
        "results": [food.as_dict(with_servings=provider.name == MealEntry.PROVIDER_LOCAL) for food in results],
    }
