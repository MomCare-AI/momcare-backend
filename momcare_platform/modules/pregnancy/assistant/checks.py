"""Checks on the model's answer before she reads it (pure functions).

- The model is told to reply with ``URGENT_TOKEN`` when it thinks the matter is
  urgent: that becomes ``danger_sign`` (no catalogue codes), whatever else the
  answer says.
- A number with a dose unit (mg, mcg, g, ml, IU, tablet(s), unit(s), drops;
  their Urdu words too) or diagnosis phrasing ("you have pre-eclampsia", "you
  are suffering from ...") -> ``not_answered``: a dose or a diagnosis is her
  care team's, never the assistant's. The rule is strict on purpose (a gram
  amount of protein is refused too).
- Anything else is cut at ``MAX_ANSWER_CHARS``.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

URGENT_TOKEN = "[[URGENT]]"  # noqa: S105 - a fixed marker, not a secret
MAX_ANSWER_CHARS = 1200

KIND_ANSWER = "answer"
KIND_NOT_ANSWERED = "not_answered"
KIND_DANGER_SIGN = "danger_sign"

_NUMBER = r"\d+(?:[.,]\d+)?(?:\s*(?:-|to|or|–)\s*\d+(?:[.,]\d+)?)?"
_DOSE = re.compile(
    rf"(?<![\w.]){_NUMBER}\s*(?:mg|mcg|µg|μg|ug|g|gm|gms|grams?|milligrams?|micrograms?|ml|mls|millilit(?:re|er)s?|"
    r"iu|i\.u\.|international units?|tablets?|tabs?|capsules?|pills?|units?|drops?)(?![a-z])",
    re.IGNORECASE,
)
_DOSE_UR = re.compile(rf"{_NUMBER}\s*(?:ملی\s*گرام|مائیکرو\s*گرام|گرام|ملی\s*لیٹر|گولیاں|گولی|کیپسول|قطرے|یونٹ)")

_CONDITIONS = (
    r"infection|disease|syndrome|disorder|pre-?eclampsia|eclampsia|diabetes|anaemia|anemia|hypertension|"
    r"placenta (?:praevia|previa)|placental abruption|abruption|cholestasis|thyroid|miscarriage|ectopic|uti|"
    r"sepsis|depression|cancer|tumou?r|hyperemesis"
)
_DIAGNOSIS = (
    re.compile(r"\byou(?:'re| are) (?:probably |likely |definitely )?suffering from\b", re.IGNORECASE),
    re.compile(r"\byou(?: have been| were| are| have) (?:been )?diagnosed with\b", re.IGNORECASE),
    re.compile(r"\byour diagnosis is\b", re.IGNORECASE),
    re.compile(r"\b(?:it|this) (?:sounds|looks|seems) like you (?:have|are having)\b", re.IGNORECASE),
    re.compile(
        r"(?<!\bif )(?<!\bwhen )(?<!\bdo )(?<!\bunless )\byou(?:'ve| have| probably have| likely have| may have| "
        r"might have| could have| definitely have| clearly have| have got)\s+(?:an? )?(?:[\w-]+ ){0,2}"
        rf"(?:{_CONDITIONS})\b",
        re.IGNORECASE,
    ),
    re.compile(r"آپ\s+(?:کو\s+)?(?:\S+\s+){0,4}میں\s+مبتلا"),
    re.compile(r"آپ\s+کو\s+(?:\S+\s+){0,3}(?:بیماری|انفیکشن|ذیابیطس|پری\s*ایکلیمپسیا)\s+ہے"),
)


@dataclass(frozen=True)
class Checked:
    kind: str
    text: str


def _ascii_digits(text: str) -> str:
    return "".join(str(unicodedata.digit(ch)) if not ch.isascii() and ch.isdigit() else ch for ch in text)


def has_dose(text: str) -> bool:
    plain = _ascii_digits(text)
    return bool(_DOSE.search(plain) or _DOSE_UR.search(plain))


def has_diagnosis(text: str) -> bool:
    return any(pattern.search(text) for pattern in _DIAGNOSIS)


def cap(text: str, limit: int = MAX_ANSWER_CHARS) -> str:
    """At most ``limit`` characters, cut at the last sentence end (else word)
    before it."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(mark) for mark in (". ", "۔", "? ", "! ", "\n"))
    if end >= limit // 2:
        return cut[: end + 1].rstrip()
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut).rstrip() + "…"


def check_answer(text: str | None) -> Checked | None:
    """The answer as she may read it, or None when there is no usable text."""
    if not isinstance(text, str) or not text.strip():
        return None
    if URGENT_TOKEN in text or URGENT_TOKEN.strip("[]") == text.strip().strip("[]"):
        return Checked(KIND_DANGER_SIGN, "")
    if has_dose(text) or has_diagnosis(text):
        return Checked(KIND_NOT_ANSWERED, "")
    return Checked(KIND_ANSWER, cap(text))
