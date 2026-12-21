"""Keeping patient details out of support tickets (Phase 20, design A5).

A support ticket is read by the MomCare team, who have no business seeing any
woman's record. The desk is built so it never needs one (no attachments, no
link from a ticket to a patient, the console never resolves anything in a
ticket into clinical data), and the text is **screened before it is stored**:

- anything shaped like a national-ID number (13 digits, with or without the
  5-7-1 dashes) is refused for every requester -- staff have no reason to type
  one in a support request;
- for hospital staff, any MRN, national ID, phone number or email address that
  belongs to a patient **of their own hospital** is refused: an exact match
  against that hospital's records only (the request's own tenant scope), never
  a guess.

What it cannot catch, said plainly: names (a patient's name is often also a
colleague's, and refusing every name would make the desk unusable), dates of
birth and free descriptions. Those are covered by the requester's explicit
"no patient details" confirmation, the notice on every response, and the
platform team's redaction of a message that slipped through.

The refusal names the *kind* of detail found, never the text that matched.
"""

from __future__ import annotations

import re
import unicodedata

from django.conf import settings
from django.db.models import CharField, Func, Q
from django.db.models.functions import Lower, Right


class _Digits(Func):
    """The stored value with every non-digit removed, so "0300-1234567" on her
    record matches "0300 1234567" in a ticket (only the exact text matched)."""

    function = "REGEXP_REPLACE"
    template = "%(function)s(%(expressions)s, '[^0-9]', '', 'g')"
    output_field = CharField()


# Dashes, spaces or dots between the 5-7-1 groups: "35202 1234567 1" got through.
# Review batch 37: so did the en/em dash a phone or Word puts in when text
# is pasted, a slash and an underscore ("35202\u20131234567\u20131").
# Review batch 51: up to three of them ("35202 - 1234567 - 1"); invisible
# characters (zero-width space, soft hyphen) are removed before any check.
_ID_SEP = r"[-\s./_\u2010-\u2015\u2212]{0,3}"
_INVISIBLE = re.compile("[\u00ad\u200b-\u200d\u2060\ufeff]")
# A phone is compared on its last ten digits: "0300 4445556" in a ticket and
# "+92 300 4445556" on her record are one number (review batch 51).
PHONE_TAIL = 10
NATIONAL_ID = re.compile(rf"(?<!\d)\d{{5}}{_ID_SEP}\d{{7}}{_ID_SEP}\d(?!\d)")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_-]{3,40}")
_NUMBER = re.compile(r"\+?\d[\d\s()-]{5,22}\d")
# Review batch 63: a phone or MRN written with dots, an en dash or a non-breaking
# space ("0300.444.5556", "MRN\u201355021") was never a candidate: every dash
# becomes "-", a dot or space between digits "-", before any check.
_DASHES = re.compile("[\u2010-\u2015\u2212]")
_DIGIT_DOT = re.compile(r"(?<=\d)[.\u00a0](?=\d)")
# A label and its number with a space or colon between ("MRN 55021"): the
# record may keep it joined either way.
_LABELLED = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,10})[\s:#]{1,3}(\d[A-Za-z0-9/_-]{2,30})")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Public names for reuse elsewhere (her AI assistant strips these shapes from
# her question before it leaves the platform): one set of patterns, never a copy.
EMAIL = _EMAIL
NUMBER = _NUMBER
INVISIBLE = _INVISIBLE

KIND_LABELS = {
    "national_id_number": "a national ID number",
    "patient_identifier": "a patient's MRN, national ID or phone number",
    "patient_email": "a patient's email address",
}


class PatientDetailsFound(ValueError):
    def __init__(self, kinds: list[str]):
        self.kinds = kinds
        found = ", ".join(KIND_LABELS[k] for k in kinds)
        super().__init__(
            f"This looks like it contains patient details ({found}). Support requests must never include patient "
            "information: describe the problem without names, ID numbers, MRNs, phone numbers or dates of birth."
        )


def _candidates(text: str) -> set[str]:
    """Every token that could be a stored identifier, in the forms records keep."""
    found: set[str] = set()
    for token in _TOKEN.findall(text):
        if any(ch.isdigit() for ch in token):
            found.update({token, token.upper(), token.lower()})
            digits = re.sub(r"\D", "", token)
            if len(digits) >= 5:
                found.update({digits, f"+{digits}"})
    for label, number in _LABELLED.findall(text):
        for joined in (f"{label}-{number}", f"{label}{number}", f"{label} {number}"):
            found.update({joined, joined.upper(), joined.lower()})
    for number in _NUMBER.findall(text):
        digits = re.sub(r"\D", "", number)
        if len(digits) >= 7:
            found.update({digits, f"+{digits}", number.strip()})
    return found


def _plain(text: str) -> str:
    """Invisible characters removed and every digit in ASCII (an Arabic-Indic
    ``٣٥٢٠٢`` is ``35202``), so no check is dodged by how it was typed."""
    text = _INVISIBLE.sub("", text)
    text = _DIGIT_DOT.sub("-", _DASHES.sub("-", text)).replace("\u00a0", " ")
    return "".join(str(unicodedata.digit(ch)) if not ch.isascii() and ch.isdigit() else ch for ch in text)


# Public for reuse (see EMAIL above). Without invisible characters in the input
# the result has the same length, character for character.
plain = _plain


def screen(texts, *, organization_id=None) -> None:
    """Raise ``PatientDetailsFound`` when ``texts`` carry patient details.
    ``organization_id``: the requester's hospital (None for an NGO member or a
    platform admin: the pattern check only)."""
    joined = _plain("\n".join(t for t in texts if t))
    kinds: list[str] = []
    if NATIONAL_ID.search(joined):
        kinds.append("national_id_number")
    if organization_id is not None:
        from momcare_platform.core.patients.models import Patient  # noqa: PLC0415
        from momcare_platform.core.users.models import User  # noqa: PLC0415

        candidates = _candidates(joined)
        digits = {c for c in candidates if c.isdigit() and len(c) >= 7}
        tails = {d[-PHONE_TAIL:] for d in digits if len(d) >= PHONE_TAIL}
        emails = {e.lower() for e in _EMAIL.findall(joined)}
        if candidates and (
            Patient.objects.filter(organization_id=organization_id)
            .annotate(
                _mrn_lower=Lower("mrn"),
                _id_digits=_Digits("national_id"),
                _phone_digits=_Digits("phone"),
                _phone_tail=Right(_Digits("phone"), PHONE_TAIL),
            )
            .filter(
                Q(_mrn_lower__in={c.lower() for c in candidates})
                | Q(national_id__in=candidates)
                | Q(phone__in=candidates)
                | Q(_id_digits__in=digits)
                | Q(_phone_digits__in=digits)
                | Q(_phone_tail__in=tails)
            )
            .exists()
            or User.objects.filter(organization_id=organization_id, role__code=settings.ROLE_PATIENT)
            .annotate(_phone_digits=_Digits("phone"), _phone_tail=Right(_Digits("phone"), PHONE_TAIL))
            .filter(Q(phone__in=candidates) | Q(_phone_digits__in=digits) | Q(_phone_tail__in=tails))
            .exists()
        ):
            kinds.append("patient_identifier")
        if (
            emails
            and User.objects.filter(
                organization_id=organization_id, role__code=settings.ROLE_PATIENT, email__in=emails
            ).exists()
        ):
            kinds.append("patient_email")
    if kinds:
        raise PatientDetailsFound(kinds)
