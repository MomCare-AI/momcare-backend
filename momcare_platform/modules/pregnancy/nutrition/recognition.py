"""Meal-photo recognition behind one small interface (Phase 14, MC-020).

An engine looks at the photo and answers **only what is on the plate and how
much**: a short list of ``DetectedItem(name, estimated_grams, confidence)``.
It never answers nutrient numbers -- those are looked up by the server in the
food tables (``photo_analysis``), so a total can be checked against USDA, not
against a model's arithmetic.

- ``OpenRouterVisionEngine`` (``"ai_vision"``): sends the stored photo (already
  checked, EXIF stripped) to an OpenRouter vision model with a fixed JSON-only
  prompt. ``external = True``: it runs only with her ``ai_meal_recognition``
  consent, and the request carries the prompt and the image, nothing else.
  The answer is parsed defensively (``parse_items``): junk is refused,
  numbers are clamped, at most ``MAX_ITEMS`` items, nutrient keys ignored.
- ``NoGuessEngine`` (``"none"``): no guess; she says what she ate.
- ``FakeMealEngine`` (``"fake"``, tests and development only): "recognises"
  the local foods in ``MOMCARE_FAKE_MEAL_GUESSES`` (or lentils and roti), with
  each food's first household serving as the portion. Labelled ``engine:
  "fake"`` on every photo so a fake guess can never pass for a real one.

Whatever an engine says stays an *estimate* until she confirms it.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Protocol

from django.conf import settings

from momcare_platform.core.ai import openrouter_client
from momcare_platform.modules.pregnancy.nutrition import food_table

MAX_ITEMS = 8
MIN_GRAMS = 5.0
MAX_GRAMS = 1500.0
MAX_NAME = 80
UNKNOWN = "unknown"
VISION_MAX_TOKENS = 600
VISION_TIMEOUT_SECONDS = 30.0

_ROWS = {row["code"]: row for row in food_table.FOODS}


@dataclass(frozen=True)
class DetectedItem:
    name: str
    estimated_grams: float | None
    confidence: float | None

    @property
    def recognised(self) -> bool:
        return self.name != UNKNOWN


class RecognitionFailed(Exception):
    """The engine gave no usable answer. ``str(exc)`` is safe to log (no image,
    no answer text)."""


class MealEngine(Protocol):
    name: str
    # True when the photo leaves the platform (needs her consent first).
    external: bool

    def recognise(self, image_bytes: bytes, mime_type: str) -> list[DetectedItem]: ...


class NoGuessEngine:
    name = "none"
    external = False

    def recognise(self, image_bytes: bytes, mime_type: str) -> list[DetectedItem]:
        return []


class FakeMealEngine:
    name = "fake"
    external = False

    def recognise(self, image_bytes: bytes, mime_type: str) -> list[DetectedItem]:
        codes = settings.MOMCARE_FAKE_MEAL_GUESSES or ["lentils_cooked", "roti_plain"]
        out = []
        for code in codes:
            row = _ROWS.get(code)
            if row is not None:
                grams = row["servings"][0]["grams"] if row["servings"] else 100.0
                out.append(DetectedItem(row["name"], float(grams), 0.5))
        return out


VISION_PROMPT = """You are looking at a photo of a meal. List the separate foods you can see and estimate how much of each is on the plate.

Answer with JSON only, exactly in this shape:
{"items": [{"name": "chicken biryani", "estimated_grams": 250, "confidence": 0.8}]}

Rules:
- name: a short, generic English food name as it would appear in a food composition table (for example "chicken biryani", "plain yogurt", "chapati", "lentil curry", "boiled egg"). Never a brand. If you cannot tell what a food is, use "unknown".
- estimated_grams: your best estimate of the edible amount in grams, as a number.
- confidence: a number from 0 to 1, how sure you are of what the food is.
- At most 8 items. If the photo shows no food, answer {"items": []}.
- Do not give calories or any nutrient values. Do not describe people, places, text or anything other than the food."""


def _number(value) -> float | None:
    # bool is an int in Python; "true" is not a weight.
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
# Letters (any script), digits, spaces and a little punctuation; anything else
# (markup, control characters, quotes) is dropped from a name.
_NAME_JUNK = re.compile(r"[^\w\s,'()&/-]", re.UNICODE)
_TAG = re.compile(r"<[^>]*>")


def _clean_name(value) -> str | None:
    if not isinstance(value, str):
        return None
    name = " ".join(_NAME_JUNK.sub(" ", _TAG.sub(" ", value)).split())[:MAX_NAME].strip()
    if not name or not any(ch.isalpha() for ch in name):
        return None
    return UNKNOWN if name.lower() == UNKNOWN else name


def parse_items(content: str | None) -> list[DetectedItem]:
    """The model's answer -> at most ``MAX_ITEMS`` detected items.

    Raises ``RecognitionFailed`` when the answer is not the JSON asked for, or
    has items none of which is usable. Grams are clamped to
    ``MIN_GRAMS``..``MAX_GRAMS`` (a missing or impossible weight becomes None:
    she types it), confidence to 0..1. Any other key -- calories, nutrients --
    is ignored: nutrients come from the food tables only."""
    if not content or not isinstance(content, str):
        raise RecognitionFailed("empty answer")
    try:
        body = json.loads(_FENCE.sub("", content.strip()))
    except ValueError:
        raise RecognitionFailed("answer was not JSON") from None
    raw = body.get("items") if isinstance(body, dict) else body
    if not isinstance(raw, list):
        raise RecognitionFailed("answer had no items list")
    items = []
    for entry in raw[:MAX_ITEMS]:
        if not isinstance(entry, dict):
            continue
        name = _clean_name(entry.get("name"))
        if name is None:
            continue
        grams = _number(entry.get("estimated_grams"))
        if grams is not None:
            grams = None if grams <= 0 else float(round(min(max(grams, MIN_GRAMS), MAX_GRAMS)))
        confidence = _number(entry.get("confidence"))
        if confidence is not None:
            confidence = round(min(max(confidence, 0.0), 1.0), 2)
        items.append(DetectedItem(name, grams, confidence))
    if raw and not items:
        raise RecognitionFailed("no usable item in the answer")
    return items


def vision_model() -> str:
    return settings.MOMCARE_MEAL_VISION_MODEL


class OpenRouterVisionEngine:
    name = "ai_vision"
    external = True

    def recognise(self, image_bytes: bytes, mime_type: str) -> list[DetectedItem]:
        if not settings.OPENROUTER_API_KEY:
            raise RecognitionFailed("no OpenRouter key")
        content = openrouter_client.generate_with_image(
            VISION_PROMPT,
            image_bytes,
            mime_type=mime_type,
            model=vision_model(),
            max_tokens=VISION_MAX_TOKENS,
            timeout=VISION_TIMEOUT_SECONDS,
        )
        if content is None:
            raise RecognitionFailed("the AI call failed")
        return parse_items(content)


class EngineUnavailable(RuntimeError):
    pass


def get_engine() -> MealEngine:
    name = settings.MOMCARE_MEAL_RECOGNITION_ENGINE
    if name == "none":
        return NoGuessEngine()
    if name == "fake":
        return FakeMealEngine()
    if name == "ai_vision":
        return OpenRouterVisionEngine()
    raise EngineUnavailable(f"Unknown meal recognition engine {name!r} (DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE).")
