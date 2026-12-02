"""Food search behind one small interface (Phase 14).

Two providers, one shape (``Food`` with ``Serving`` rows, nutrients per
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

``get_provider()`` picks; ``provider_named()`` resolves the provider an entry
names. The server always looks the food up again when she logs it: nutrient
numbers sent by the app are never trusted.
"""

from __future__ import annotations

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


# ── Choosing ─────────────────────────────────────────────────────────────────


def get_provider():
    return FatSecretProvider() if fatsecret_configured() else LocalFoodProvider()


def provider_named(name: str):
    if name == MealEntry.PROVIDER_LOCAL:
        return LocalFoodProvider()
    if name == MealEntry.PROVIDER_FATSECRET and fatsecret_configured():
        return FatSecretProvider()
    return None


def search(query: str) -> dict:
    """The search response body: results plus which provider answered."""
    provider = get_provider()
    fallback_reason = ""
    try:
        results = provider.search(query)
    except ProviderUnavailable as exc:
        logger.warning("Food search provider %s unavailable: %s", provider.name, exc)
        provider, fallback_reason = LocalFoodProvider(), "provider_unavailable"
        results = provider.search(query)
    if provider.name == MealEntry.PROVIDER_LOCAL and not fallback_reason and not fatsecret_configured():
        fallback_reason = "no_api_key"
    return {
        "provider": provider.name,
        "fallback_reason": fallback_reason or None,
        "source": food_table.SOURCE if provider.name == MealEntry.PROVIDER_LOCAL else "FatSecret Platform API",
        "results": [food.as_dict(with_servings=provider.name == MealEntry.PROVIDER_LOCAL) for food in results],
    }
