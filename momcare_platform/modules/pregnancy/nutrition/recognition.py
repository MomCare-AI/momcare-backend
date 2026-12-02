"""Meal-photo recognition behind one small interface (Phase 14, MC-020).

"We think this is..., is this correct?" needs a real food-recognition model,
and none is built or validated here. So the default engine is honest about it:

- ``NoGuessEngine`` (``"none"``, the default everywhere): returns no guess. The
  app shows "We could not recognise this meal -- what did you eat?" and she
  picks or types the foods. A fabricated guess is never shown.
- ``FakeMealEngine`` (``"fake"``, tests and development only): suggests the
  local foods in ``MOMCARE_FAKE_MEAL_GUESSES`` (or lentils and roti), labelled
  ``engine: "fake"`` on every photo so a fake guess can never pass for a real one.

A real engine plugs in here (``get_engine``) and returns local food codes with
a confidence; whatever it returns stays a *suggestion* until she confirms.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from django.conf import settings

from momcare_platform.modules.pregnancy.nutrition import food_table

_NAMES = {row["code"]: row["name"] for row in food_table.FOODS}


@dataclass(frozen=True)
class Guess:
    food_code: str
    confidence: float

    def as_dict(self) -> dict:
        return {"food_code": self.food_code, "name": _NAMES.get(self.food_code, ""), "confidence": self.confidence}


class MealEngine(Protocol):
    name: str

    def recognise(self, image_bytes: bytes) -> list[Guess]: ...


class NoGuessEngine:
    name = "none"

    def recognise(self, image_bytes: bytes) -> list[Guess]:
        return []


class FakeMealEngine:
    name = "fake"

    def recognise(self, image_bytes: bytes) -> list[Guess]:
        codes = settings.MOMCARE_FAKE_MEAL_GUESSES or ["lentils_cooked", "roti_plain"]
        return [Guess(code, 0.5) for code in codes if code in _NAMES]


class EngineUnavailable(RuntimeError):
    pass


def get_engine() -> MealEngine:
    name = settings.MOMCARE_MEAL_RECOGNITION_ENGINE
    if name == "none":
        return NoGuessEngine()
    if name == "fake":
        return FakeMealEngine()
    raise EngineUnavailable(f"Unknown meal recognition engine {name!r} (DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE).")
