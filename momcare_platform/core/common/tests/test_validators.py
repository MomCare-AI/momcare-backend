"""The shared input rules (core/common/validators.py), one rule at a time.

Pure-function tests: each pair is "a value the frontend accepts passes" and
"a value the frontend refuses is refused here too". The API-level tests that
prove the rules are actually wired into the serializers live beside each app
(and in core/common/tests/test_validation_api.py).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from momcare_platform.core.common import validators as v


def ok(rule, value):
    rule(value)


def bad(rule, value):
    with pytest.raises(ValidationError):
        rule(value)


@pytest.mark.parametrize(
    "value", ["Ayesha", "Mary-Jane", "O'Brien", "Anne Marie", "Jr.", "عائشہ", "Zoë", "José María"]
)
def test_person_names_accepted(value):
    ok(v.validate_person_name, value)


@pytest.mark.parametrize(
    "value",
    ["123", "A", "Ayesha1", "...", "-Ann", "Ann--Marie", "Ann  Marie", "Ann_Marie", "x" * 61, "Ann!"],
)
def test_person_names_refused(value):
    bad(v.validate_person_name, value)


@pytest.mark.parametrize("value", ["Lahore", "Khyber Pakhtunkhwa", "St. John's", "Dar es Salaam"])
def test_places_accepted(value):
    ok(v.validate_place, value)


@pytest.mark.parametrize("value", ["Lahore 2", "L", "x" * 81, "City#"])
def test_places_refused(value):
    bad(v.validate_place, value)


@pytest.mark.parametrize("value", ["Shifa International Hospital", "St. Mary's (Branch 2)", "A&B Clinic / OPD-1"])
def test_org_names_accepted(value):
    ok(v.validate_org_name, value)


@pytest.mark.parametrize("value", ["123", "H", "Clinic — Main", "Clinic!", "x" * 201])
def test_org_names_refused(value):
    bad(v.validate_org_name, value)


@pytest.mark.parametrize("value", ["House 12, Street 4", "Flat #3/B", "F-7"])
def test_address_lines_accepted(value):
    ok(v.validate_address_line, value)


@pytest.mark.parametrize("value", ["ab", "---", "House <12>", "x" * 201])
def test_address_lines_refused(value):
    bad(v.validate_address_line, value)


@pytest.mark.parametrize("value", ["44000", "SW1A 1AA", "12345-6789"])
def test_postal_codes_accepted(value):
    ok(v.validate_postal_code, value)


@pytest.mark.parametrize("value", ["12", "12345678901", "-1234", "12#45"])
def test_postal_codes_refused(value):
    bad(v.validate_postal_code, value)


@pytest.mark.parametrize("value", ["PMDC-12345", "REG/2026/01", "MC-BAND-0001"])
def test_registration_numbers_accepted(value):
    ok(v.validate_registration_number, value)


@pytest.mark.parametrize("value", ["AB", "x" * 41, "-ABC", "AB#12"])
def test_registration_numbers_refused(value):
    bad(v.validate_registration_number, value)


@pytest.mark.parametrize("value", ["+92 300 1234567", "0300-1234567", "(051) 2345678", "1234567"])
def test_phones_accepted(value):
    ok(v.validate_phone, value)


@pytest.mark.parametrize(
    "value",
    ["123456", "1234567890123456", "0300 123456a", "92+3001234567", "++923001234567", "0000000000"],
)
def test_phones_refused(value):
    bad(v.validate_phone, value)


@pytest.mark.parametrize("value", ["name@hospital.com", "first.last+tag@sub.example.org", "A@b.co"])
def test_emails_accepted(value):
    ok(v.validate_email_strict, value)


@pytest.mark.parametrize(
    "value",
    [
        "name@gmail",  # no TLD
        ".name@x.com",  # dot at the start
        "name.@x.com",  # dot at the end
        "na..me@x.com",  # two dots
        "name@-x.com",
        "name@x.c0m",
        '"quoted"@x.com',
        "name@[127.0.0.1]",
        f"{'a' * 245}@example.com",  # over 254
    ],
)
def test_emails_refused_per_p4(value):
    bad(v.validate_email_strict, value)


@pytest.mark.parametrize("value", ["Abcdefg1", "Str0ngPass!", "X" * 7 + "1"])
def test_passwords_accepted(value):
    ok(v.validate_password_shape, value)


@pytest.mark.parametrize("value", ["Short1A", "alllowercase1", "NoDigitsHere", "A1" + "x" * 127])
def test_passwords_refused(value):
    bad(v.validate_password_shape, value)


def test_date_of_birth_bounds():
    today = timezone.localdate()
    ok(v.validate_date_of_birth, today - timedelta(days=365 * 25))
    bad(v.validate_date_of_birth, today + timedelta(days=1))
    bad(v.validate_date_of_birth, today - timedelta(days=365 * 121))


def test_lmp_bounds():
    today = timezone.localdate()
    ok(v.validate_lmp, today - timedelta(weeks=20))
    ok(v.validate_lmp, today - timedelta(weeks=44))
    bad(v.validate_lmp, today + timedelta(days=1))
    bad(v.validate_lmp, today - timedelta(weeks=44, days=1))


def test_recorded_at_allows_a_little_clock_skew_but_not_the_future():
    now = timezone.now()
    ok(v.validate_recorded_at, now + timedelta(minutes=4))
    bad(v.validate_recorded_at, now + timedelta(minutes=6))


@pytest.mark.parametrize(
    ("gravida", "para", "fields"),
    [
        (1, 0, set()),
        (20, 20, set()),
        (None, None, set()),
        (0, 0, {"gravida"}),
        (21, 0, {"gravida"}),
        (3, 21, {"para"}),
        (2, 3, {"para"}),
    ],
)
def test_gravida_para(gravida, para, fields):
    assert set(v.check_gravida_para(gravida, para)) == fields


def test_label_needs_a_letter_or_digit():
    ok(v.validate_label, "High BP")
    ok(v.validate_label, "2nd visit")
    bad(v.validate_label, "---")


def test_the_vitals_table_is_the_frontends():
    """Builder's call: the frontend's published table is the one table."""
    expected = {
        "systolic_bp": (50, 300),
        "diastolic_bp": (20, 200),
        "heart_rate": (20, 250),
        "body_temp_f": (80, 115),
        "hemoglobin": (2, 25),
        "blood_glucose": (20, 800),
        "stress_score": (0, 10),
        "phys_activity_score": (0, 10),
        "age": (10, 60),
        # Phase 3 additions; the frontend's vitalLimits.ts gains the same two.
        "spo2": (50, 100),
        "respiratory_rate": (4, 60),
    }
    assert {k: (int(lo), int(hi)) for k, (lo, hi, _u, _l) in v.VITAL_LIMITS.items()} == expected


def test_the_rules_payload_is_built_from_the_same_constants():
    payload = v.rules_payload()
    assert payload["person_name"]["max_length"] == v.PERSON_NAME_MAX
    assert payload["vitals"]["systolic_bp"] == {"min": 50.0, "max": 300.0, "unit": "mmHg", "label": "Systolic BP"}
    assert payload["lmp"]["max_weeks_ago"] == 44
