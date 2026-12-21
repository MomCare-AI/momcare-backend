"""What a valid value looks like, in one place, for every write endpoint.

These rules mirror the frontend's own (``momcare_web/src/shared/lib/validation.ts``
and ``src/features/monitoring/vitalLimits.ts``) and the contract the frontend
wrote down for us (``docs/backend-request-validation-and-email.md``). The
browser check only keeps obvious mistakes from leaving the page; this is the
boundary, because the API is also called by Postman, the Flutter app and
anything else that can send JSON. A patient once went in as ``first_name: "123"``.

Two shapes are exported:

- plain validator functions (``validate_person_name`` …) that raise Django's
  ``ValidationError`` with one short, field-level message. DRF runs them as
  field validators and turns the error into a 400, and the model layer could
  use them too;
- ``ValidatedFieldsMixin``, which a serializer composes and then names its
  fields in ``field_rules`` — so the rule a field follows is declared once,
  next to the serializer, rather than as a hand-written ``validate_<field>``
  copy in each of twenty serializers that would drift apart.

``RULES`` describes every rule as data; ``GET /api/meta/validation-rules/``
serves it, so the web portal and the Flutter app can read the same numbers
instead of keeping their own copies.

Blank values are not checked here: DRF never runs field validators on ``""``
for a field that allows blank, which is exactly the "optional means you may
leave it empty" behaviour every form already has. Required-ness stays on the
field itself (``required=``/``allow_blank=``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django.utils import timezone

# ── Characters ───────────────────────────────────────────────────────────────
#
# Python's ``re`` has no ``\p{L}``. ``[^\W\d_]`` is the standard spelling of "a
# letter in any alphabet": a word character that is neither a digit nor an
# underscore. Combining marks (Arabic harakat, Devanagari matras, Urdu's
# zer/zabar) are word characters too, so names written in those scripts pass,
# which is the point of "letters of any alphabet".
_LETTER = r"[^\W\d_]"
_APOSTROPHES = "'’"  # straight and typographic, the frontend accepts both
_NAME_PUNCT = f" .{_APOSTROPHES}-"

# Start with a letter, end with a letter or a full stop ("Jr."), and only
# letters and the four punctuation marks in between.
_NAME_RE = re.compile(rf"^{_LETTER}(?:(?:{_LETTER}|[{_NAME_PUNCT}])*(?:{_LETTER}|\.))?$")
_DOUBLED_PUNCT_RE = re.compile(rf"([{_NAME_PUNCT}])\1")
_HAS_LETTER_RE = re.compile(_LETTER)
_HAS_LETTER_OR_DIGIT_RE = re.compile(r"[^\W_]")
_ORG_NAME_RE = re.compile(rf"^(?:{_LETTER}|[0-9 &.,{_APOSTROPHES}()/-])+$")
_ADDRESS_RE = re.compile(rf"^(?:{_LETTER}|[0-9 ,.#/&{_APOSTROPHES}()-])+$")
_POSTAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 -]{1,8}[A-Za-z0-9]$")
_REGISTRATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ./-]{1,38}[A-Za-z0-9]$")
_NATIONAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{3,18}[A-Za-z0-9]$")
_PHONE_CHARS_RE = re.compile(r"^[\d+\-() ]+$")
# Phase 15: a firmware / hardware / app version as a band SDK reports it
# ("2.4.1", "v1.0.3-rc2", "HW rev C (2025)"). ASCII only: it is compared
# exactly against the approved-model list, where look-alike characters would
# make two versions that print the same compare different.
_VERSION_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9 ._+()-]{0,62}[A-Za-z0-9)])?$")

# Proposal P4 (adopted 1 Dec): a strict standard check. Local part is RFC 5322
# dot-atom (so no dot at either end and never two in a row); the domain is one
# or more DNS labels and a TLD of letters. Quoted local parts, IP-literal
# domains and single-label domains are legal on paper and never typed by a real
# hospital or patient; refusing them catches typos such as "name@gmail".
_EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_EMAIL_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_EMAIL_RE = re.compile(rf"^{_EMAIL_ATOM}(?:\.{_EMAIL_ATOM})*@(?:{_EMAIL_LABEL}\.)+[A-Za-z]{{2,63}}$")

PERSON_NAME_MIN, PERSON_NAME_MAX = 2, 60
PLACE_MIN, PLACE_MAX = 2, 80
ORG_NAME_MIN, ORG_NAME_MAX = 2, 200
ADDRESS_LINE_MIN, ADDRESS_LINE_MAX = 3, 200
PHONE_DIGITS_MIN, PHONE_DIGITS_MAX = 7, 15
EMAIL_MAX = 254
PASSWORD_MIN, PASSWORD_MAX = 8, 128
DOB_MAX_YEARS = 120
LMP_MAX_WEEKS = 44
RECORDED_AT_SKEW = timedelta(minutes=5)
GRAVIDA_MIN, GRAVIDA_MAX = 1, 20
PARA_MIN, PARA_MAX = 0, 20
LABEL_MAX = 100
# Free text (10 Dec 2026 audit: notes, reasons and templates had no cap at all). The
# portal's boxes carry the same numbers as maxLength.
NOTE_MAX = 5000
REASON_MAX = 2000
LONG_TEXT_MAX = 20000


def _fail(message: str) -> None:
    raise ValidationError(message)


def _text(value: Any) -> str:
    return str(value).strip()


# ── Text rules ───────────────────────────────────────────────────────────────


def validate_person_name(value: Any) -> None:
    """A person's name: letters of any alphabet, space, ``-``, ``'``, ``.``;
    2-60 characters; starts with a letter; no digits; no doubled punctuation."""
    v = _text(value)
    if any(ch.isdigit() for ch in v):
        _fail("Names cannot contain numbers.")
    if len(v) < PERSON_NAME_MIN:
        _fail(f"Must be at least {PERSON_NAME_MIN} letters.")
    if len(v) > PERSON_NAME_MAX:
        _fail(f"Must be {PERSON_NAME_MAX} characters or fewer.")
    if not _NAME_RE.match(v):
        _fail("Can only contain letters, spaces, hyphens, apostrophes and full stops, and must start with a letter.")
    if _DOUBLED_PUNCT_RE.search(v):
        _fail("Has repeated punctuation.")


def validate_place(value: Any) -> None:
    """City, state / province, country: the name rule at 2-80 characters."""
    v = _text(value)
    if any(ch.isdigit() for ch in v):
        _fail("Cannot contain numbers.")
    if len(v) < PLACE_MIN:
        _fail("Is too short.")
    if len(v) > PLACE_MAX:
        _fail(f"Must be {PLACE_MAX} characters or fewer.")
    if not _NAME_RE.match(v):
        _fail("Contains characters that are not allowed.")


def validate_org_name(value: Any) -> None:
    """A hospital, location or organisation name."""
    v = _text(value)
    if len(v) < ORG_NAME_MIN:
        _fail("Is too short.")
    if len(v) > ORG_NAME_MAX:
        _fail(f"Must be {ORG_NAME_MAX} characters or fewer.")
    if not _HAS_LETTER_RE.search(v):
        _fail("Must contain letters.")
    if not _ORG_NAME_RE.match(v):
        _fail("Contains characters that are not allowed (letters, digits, spaces and & . , ' ( ) / - only).")


def validate_address_line(value: Any) -> None:
    v = _text(value)
    if len(v) < ADDRESS_LINE_MIN:
        _fail("Is too short.")
    if len(v) > ADDRESS_LINE_MAX:
        _fail(f"Must be {ADDRESS_LINE_MAX} characters or fewer.")
    if not _HAS_LETTER_OR_DIGIT_RE.search(v):
        _fail("Must contain letters or numbers.")
    if not _ADDRESS_RE.match(v):
        _fail("Contains characters that are not allowed (letters, digits, spaces and , . # / & ' ( ) - only).")


def validate_postal_code(value: Any) -> None:
    if not _POSTAL_RE.match(_text(value)):
        _fail("Postal code must be 3 to 10 letters, digits, spaces or hyphens.")


def validate_registration_number(value: Any) -> None:
    """Registration / licence numbers and device serials."""
    if not _REGISTRATION_RE.match(_text(value)):
        _fail("Must be 3 to 40 letters or numbers (spaces, dots, dashes and slashes allowed).")


def validate_national_id(value: Any) -> None:
    if not _NATIONAL_ID_RE.match(_text(value)):
        _fail("National ID must be 5 to 20 letters, digits or dashes.")


def validate_phone(value: Any) -> None:
    """7-15 digits; only digits, spaces, ``- ( )`` and one leading ``+``; not
    all the same digit. Blank never reaches here (see the module docstring);
    callers that store into ``User.phone`` still convert blank to NULL."""
    v = _text(value)
    if not _PHONE_CHARS_RE.match(v):
        _fail("Phone number can only contain digits, spaces, brackets, + and dashes.")
    if v.count("+") > 1 or (v.count("+") == 1 and not v.startswith("+")):
        _fail("Phone number: the + can only be at the start.")
    digits = re.sub(r"\D", "", v)
    if not PHONE_DIGITS_MIN <= len(digits) <= PHONE_DIGITS_MAX:
        _fail(f"Phone number must have {PHONE_DIGITS_MIN} to {PHONE_DIGITS_MAX} digits.")
    if len(set(digits)) == 1:
        _fail("Phone number does not look real.")


def validate_email_strict(value: Any) -> None:
    """Proposal P4. Case is not checked: callers store the lowercased value."""
    v = _text(value)
    if len(v) > EMAIL_MAX:
        _fail(f"Email must be {EMAIL_MAX} characters or fewer.")
    if not _EMAIL_RE.match(v):
        _fail("Enter a valid email address, like name@hospital.com.")


def validate_label(value: Any) -> None:
    """Tag, status-label and note-template names: something to read, not only
    punctuation. Length limits stay on each field (they differ per model)."""
    if not _HAS_LETTER_OR_DIGIT_RE.search(_text(value)):
        _fail("Must contain letters or numbers.")


def validate_version(value: Any) -> None:
    """Firmware, hardware and app versions (Phase 15)."""
    if not _VERSION_RE.match(_text(value)):
        _fail("Must be 1 to 64 letters or digits (spaces and . _ + ( ) - allowed inside).")


def validate_password_shape(value: Any) -> None:
    """The portal's own rule, on top of Django's configured validators (which
    each password serializer still runs — length, commonness, similarity)."""
    v = str(value)
    if len(v) < PASSWORD_MIN:
        _fail(f"Password must be at least {PASSWORD_MIN} characters.")
    if len(v) > PASSWORD_MAX:
        _fail(f"Password must be {PASSWORD_MAX} characters or fewer.")
    if not re.search(r"[A-Z]", v):
        _fail("Password needs an uppercase letter.")
    if not re.search(r"[0-9]", v):
        _fail("Password needs a number.")


# ── Date rules ───────────────────────────────────────────────────────────────


def validate_date_of_birth(value: date) -> None:
    today = timezone.localdate()
    if value > today:
        _fail("Date of birth cannot be in the future.")
    if (today - value).days > DOB_MAX_YEARS * 365.25:
        _fail(f"Check the date of birth: it is over {DOB_MAX_YEARS} years ago.")


def check_text_length(value: Any, limit: int) -> Any:
    """``value`` unchanged when it is at most ``limit`` characters (None and "" pass)."""
    if value and len(str(value)) > limit:
        _fail(f"Must be {limit} characters or fewer (this is {len(str(value))}).")
    return value


def _as_date(value: date | datetime) -> date:
    return value.date() if isinstance(value, datetime) else value


def check_not_future(value: date | datetime | None, label: str) -> Any:
    """For something that has already happened. One day of slack: the server's "today"
    runs on UTC and a hospital ahead of it is already on tomorrow's date."""
    if value is not None and _as_date(value) > timezone.localdate() + timedelta(days=1):
        _fail(f"{label} cannot be in the future.")
    return value


def check_not_past(value: date | datetime | None, label: str) -> Any:
    """For a date still to come (a band due back), with the same one day of slack."""
    if value is not None and _as_date(value) < timezone.localdate() - timedelta(days=1):
        _fail(f"{label} cannot be in the past.")
    return value


def validate_lmp(value: date) -> None:
    """A last menstrual period: not in the future, and recent enough to belong
    to a pregnancy that is still going (44 weeks covers a post-term one)."""
    today = timezone.localdate()
    if value > today:
        _fail("The last menstrual period cannot be in the future.")
    if (today - value).days > LMP_MAX_WEEKS * 7:
        _fail(f"The last menstrual period cannot be more than {LMP_MAX_WEEKS} weeks ago.")


def validate_recorded_at(value: datetime) -> None:
    """When a reading was taken: never in the future, with a few minutes of
    allowance for a phone or band clock that runs slightly fast."""
    if value > timezone.now() + RECORDED_AT_SKEW:
        _fail("A reading cannot be recorded in the future.")
    if value.year < 1900:
        # Year 1 in a zone east of UTC is stored as a BC timestamp, which the
        # database driver cannot read back: the save's re-read answered 500.
        _fail("A date before 1900 cannot be right.")


def validate_plausible_moment(value: datetime | None) -> datetime | None:
    """A moment between 1900 and 2100 (a shift, a due time): outside it a zone
    shift crosses year 1 or 9999 and the value cannot be stored or read back."""
    if value is not None and not 1900 <= value.year <= 2100:
        _fail("Enter a date between 1900 and 2100.")
    return value


def check_gravida_para(gravida: int | None, para: int | None) -> dict[str, str]:
    """Field errors for a gravida/para pair (empty when fine). A dict, not a
    raise, so the pregnancy serializer can merge it with its other checks."""
    errors: dict[str, str] = {}
    if gravida is not None and not GRAVIDA_MIN <= gravida <= GRAVIDA_MAX:
        errors["gravida"] = f"Gravida must be between {GRAVIDA_MIN} and {GRAVIDA_MAX}."
    if para is not None and not PARA_MIN <= para <= PARA_MAX:
        errors["para"] = f"Para must be between {PARA_MIN} and {PARA_MAX}."
    if not errors and gravida is not None and para is not None and para > gravida:
        errors["para"] = "Para cannot be higher than gravida."
    return errors


# ── Vitals: plausibility, not alarm levels ───────────────────────────────────
#
# The widest values a person can physically have and still be measured. A BP of
# 200/120 is dangerous and must be accepted so the model can score it; these
# only stop an impossible entry (a typo such as a temperature of 986) from
# becoming a permanent record, since a reading can never be edited afterwards.
#
# Builder's call (Phase 1): the frontend's published table
# (``vitalLimits.ts`` / ``backend-request-validation-and-email.md``) is the one
# table. It differed from the old backend bounds in four places - systolic min
# 40->50, heart rate max 300->250, haemoglobin max 24->25, glucose max 600->800 -
# and the frontend's numbers are the ones the portal already enforces and the
# document the clinicians' team reviewed. Served to clients by
# ``GET /api/meta/validation-rules/`` so the two copies cannot drift again.
VITAL_LIMITS: dict[str, tuple[Decimal, Decimal, str, str]] = {
    # field: (min, max, unit, label)
    "age": (Decimal("10"), Decimal("60"), "years", "Age"),
    "systolic_bp": (Decimal("50"), Decimal("300"), "mmHg", "Systolic BP"),
    "diastolic_bp": (Decimal("20"), Decimal("200"), "mmHg", "Diastolic BP"),
    "heart_rate": (Decimal("20"), Decimal("250"), "bpm", "Heart rate"),
    "body_temp_f": (Decimal("80"), Decimal("115"), "°F", "Body temperature"),
    "hemoglobin": (Decimal("2"), Decimal("25"), "g/dL", "Hemoglobin"),
    "blood_glucose": (Decimal("20"), Decimal("800"), "mg/dL", "Blood glucose"),
    "stress_score": (Decimal("0"), Decimal("10"), "score", "Stress score"),
    "phys_activity_score": (Decimal("0"), Decimal("10"), "score", "Physical activity score"),
    # Phase 3. Plausibility only (builder's call, not a clinical line): an
    # oximeter reads 50-100 % in practice, and a breathing rate outside 4-60
    # /min is a typing error, not a measurement. The safety net's alarm
    # lines live in momcare_model/safety_net.py.
    "spo2": (Decimal("50"), Decimal("100"), "%", "SpO2"),
    "respiratory_rate": (Decimal("4"), Decimal("60"), "/min", "Respiratory rate"),
}

# Phase 16 (antenatal visit, design C2). Plausibility again, never alarm lines
# (builder's call): a weight outside 30-200 kg, a height outside 100-220 cm, a
# fundal height outside 5-50 cm or a fetal heart rate outside 50-220 bpm is a
# typing error. The FHR display flag (110-160, FIGO 2015) is in
# modules/pregnancy/visits/flags.py, not here.
BODY_MEASURE_LIMITS: dict[str, tuple[Decimal, Decimal, str, str]] = {
    "weight_kg": (Decimal("30"), Decimal("200"), "kg", "Weight"),
    "pre_pregnancy_weight_kg": (Decimal("30"), Decimal("200"), "kg", "Pre-pregnancy weight"),
    "height_cm": (Decimal("100"), Decimal("220"), "cm", "Height"),
    "fundal_height_cm": (Decimal("5"), Decimal("50"), "cm", "Fundal height"),
    "fetal_heart_rate_bpm": (Decimal("50"), Decimal("220"), "bpm", "Fetal heart rate"),
    # Phase 18 (design C3): plausibility, not clinical lines (builder's call).
    "birth_weight_g": (Decimal("300"), Decimal("6500"), "g", "Birth weight"),
    "newborn_weight_g": (Decimal("300"), Decimal("8000"), "g", "Baby's weight"),
    "estimated_blood_loss_ml": (Decimal("0"), Decimal("5000"), "ml", "Estimated blood loss"),
}


def body_measure_message(field: str) -> str:
    low, high, unit, label = BODY_MEASURE_LIMITS[field]
    return f"{label} must be between {low:f} and {high:f} {unit}. Please correct it."


# When a glucose value was taken, which decides the safety net's bands
# (momcare_model.safety_net.GLUCOSE_METRIC_BY_CONTEXT). "unknown" is scored
# with the random bands, never the fasting ones.
GLUCOSE_CONTEXT_CHOICES = [
    ("fasting", "Fasting"),
    ("random", "Random"),
    ("post_meal_1h", "1 hour after a meal"),
    ("post_meal_2h", "2 hours after a meal"),
    ("unknown", "Timing unknown"),
]


def vital_range_message(field: str) -> str:
    """The min/max error for a vital, as a validator message.

    Django's Min/MaxValueValidator %-formats its message with the limit, so a
    literal "%" (SpO2's unit) must be doubled -- unescaped, it turned a refused
    SpO2 of 49 into a 500 instead of a 400.
    """
    low, high, unit, label = VITAL_LIMITS[field]
    unit_text = "" if unit == "score" else f" {unit}"
    # "to be recorded": a teammate read "Hemoglobin must be between 2 and 25"
    # as the normal range (21 Dec 2026). These are only the widest values a
    # person can have; the normal ranges are the safety net's.
    return f"{label} must be between {low:f} and {high:f}{unit_text} to be recorded. Please correct it.".replace(
        "%", "%%"
    )


# ── Serializer wiring ────────────────────────────────────────────────────────

RULE_VALIDATORS: dict[str, Callable[[Any], None]] = {
    "person_name": validate_person_name,
    "place": validate_place,
    "org_name": validate_org_name,
    "address_line": validate_address_line,
    "postal_code": validate_postal_code,
    "registration_number": validate_registration_number,
    "national_id": validate_national_id,
    "phone": validate_phone,
    "email": validate_email_strict,
    "label": validate_label,
    "version": validate_version,
    "password": validate_password_shape,
    "date_of_birth": validate_date_of_birth,
    "lmp": validate_lmp,
    "recorded_at": validate_recorded_at,
}


class ValidatedFieldsMixin:
    """Attach the shared rules to a serializer's fields by name.

    ``field_rules = {"first_name": "person_name", "email": "email"}``. The rule
    is appended to whatever validators the field already has (a model's
    ``UniqueValidator`` is kept), so it runs exactly where DRF runs field
    validation and the error comes back under that field's own key.

    Fields given the ``email`` rule are also lowercased: an address is one
    identity whatever case it was typed in, and P4 stores it lowercase.
    """

    field_rules: ClassVar[dict[str, str]] = {}

    def get_fields(self):
        fields = super().get_fields()  # type: ignore[misc]
        for name, rule in self.field_rules.items():
            field = fields.get(name)
            if field is None or field.read_only:
                continue
            target = getattr(field, "child", None) or field
            existing = target.validators
            if rule == "email":
                # P4 is stricter than Django's EmailValidator; keeping both
                # gave two messages for one mistake.
                existing = [val for val in existing if not isinstance(val, EmailValidator)]
            target.validators = [*existing, RULE_VALIDATORS[rule]]
        return fields

    def to_internal_value(self, data):
        value = super().to_internal_value(data)  # type: ignore[misc]
        for name, rule in self.field_rules.items():
            if rule == "email" and isinstance(value.get(name), str):
                value[name] = value[name].strip().lower()
        return value


# ── Served to clients ────────────────────────────────────────────────────────


def rules_payload() -> dict[str, Any]:
    """Every rule as data, for ``GET /api/meta/validation-rules/``. Built from
    the same constants the validators above use, so it cannot disagree."""
    return {
        "person_name": {
            "min_length": PERSON_NAME_MIN,
            "max_length": PERSON_NAME_MAX,
            "allowed": "letters of any alphabet, space, hyphen, apostrophe, full stop",
            "must_start_with": "letter",
            "digits_allowed": False,
            "repeated_punctuation_allowed": False,
            "applies_to": [
                "first_name",
                "last_name",
                "emergency_contact_name",
                "emergency_contact_relation",
                "secondary provider name",
            ],
        },
        "place": {
            "min_length": PLACE_MIN,
            "max_length": PLACE_MAX,
            "allowed": "letters of any alphabet, space, hyphen, apostrophe, full stop",
            "digits_allowed": False,
            "applies_to": ["city", "state"],
        },
        "org_name": {
            "min_length": ORG_NAME_MIN,
            "max_length": ORG_NAME_MAX,
            "must_contain": "letter",
            "allowed": "letters, digits, space and & . , ' ( ) / -",
            "applies_to": ["org_name", "organisation name", "location name"],
        },
        "address_line": {
            "min_length": ADDRESS_LINE_MIN,
            "max_length": ADDRESS_LINE_MAX,
            "must_contain": "letter or digit",
            "allowed": "letters, digits, space and , . # / & ' ( ) -",
        },
        "postal_code": {"min_length": 3, "max_length": 10, "allowed": "letters, digits, space, hyphen"},
        "registration_number": {
            "min_length": 3,
            "max_length": 40,
            "allowed": "letters, digits, space, . / -",
            "applies_to": ["license_number", "registration_number", "device serial_number"],
        },
        "national_id": {"min_length": 5, "max_length": 20, "allowed": "letters, digits, dash"},
        "phone": {
            "min_digits": PHONE_DIGITS_MIN,
            "max_digits": PHONE_DIGITS_MAX,
            "allowed": "digits, space, - ( ) and one leading +",
            "all_same_digit_allowed": False,
            "blank": "allowed where optional; stored as null",
        },
        "email": {
            "max_length": EMAIL_MAX,
            "rule": (
                "valid characters only; no dot at the start or end of the local part; "
                "no two dots in a row; a real domain with a TLD"
            ),
            "stored": "lowercase",
        },
        "password": {
            "min_length": PASSWORD_MIN,
            "max_length": PASSWORD_MAX,
            "requires": ["uppercase letter", "digit"],
            "plus": "not too common, not too similar to your name or email",
        },
        "label": {"must_contain": "letter or digit", "applies_to": ["tag name", "status name", "template title"]},
        "version": {
            "min_length": 1,
            "max_length": 64,
            "allowed": "ASCII letters, digits, and inside: space . _ + ( ) -",
            "applies_to": ["band firmware", "band hardware_version", "app_version"],
        },
        "date_of_birth": {"not_in_future": True, "max_years_ago": DOB_MAX_YEARS},
        "lmp": {"not_in_future": True, "max_weeks_ago": LMP_MAX_WEEKS},
        "recorded_at": {"not_in_future": True, "clock_skew_allowance_minutes": 5},
        "gravida": {"min": GRAVIDA_MIN, "max": GRAVIDA_MAX},
        "para": {"min": PARA_MIN, "max": PARA_MAX, "not_above": "gravida"},
        "vitals": {
            field: {"min": float(low), "max": float(high), "unit": unit, "label": label}
            for field, (low, high, unit, label) in VITAL_LIMITS.items()
        },
        "vitals_rules": [
            "at least one vital",
            "blood pressure needs both systolic and diastolic",
            "diastolic must be lower than systolic",
            "glucose_context only with a blood_glucose value; defaults to unknown",
        ],
        "glucose_contexts": [code for code, _label in GLUCOSE_CONTEXT_CHOICES],
        # Phase 16: the antenatal visit's measurements and the pregnancy's
        # height / pre-pregnancy weight (plausibility only).
        "body_measures": {
            field: {"min": float(low), "max": float(high), "unit": unit, "label": label}
            for field, (low, high, unit, label) in BODY_MEASURE_LIMITS.items()
        },
    }
