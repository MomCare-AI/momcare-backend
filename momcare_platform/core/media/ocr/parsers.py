"""From OCR text to form fields: the field dictionaries for the three
document types (Phase 6, roadmap item 5). One module, pure functions, tested
against realistic OCR-shaped text in ``tests/test_parsers.py``.

Input is the engine's segments (``OCRLine``); they are first grouped into rows
(EasyOCR returns each table cell as its own segment). Each parser returns
fields keyed by the **target form's keys** -- the onboarding form's
``first_name`` / ``pregnancy.lmp`` / ``first_visit_labs.hemoglobin``, her
profile's ``national_id`` -- each as::

    {"value", "confidence", "page", "box", "needs_attention", "source_text"}

``confidence`` = the OCR confidence of the row x how certain the parsing was
(an exact label and an unambiguous value is 1.0; a guessed unit or a
two-digit year is less). ``needs_attention`` is set below
``MOMCARE_OCR_ATTENTION_THRESHOLD`` or whenever the value failed the same
validation the form applies. These are suggestions for a person to check:
nothing here is ever saved without that person pressing Save or Verify.

Dates are read **day first** (dd/mm/yyyy, as printed in Pakistan, the UK and
most of the world); a date that can only be month-first is read that way and
flagged. Units for lab values are converted to the platform's units (D23),
keeping the original value and unit beside them.

Unit conversion factors (not clinical thresholds; standard SI conversions):
- glucose mmol/L -> mg/dL: x 18.016 (molar mass of glucose 180.16 g/mol);
- hemoglobin g/L -> g/dL: / 10; mmol/L (monomer) -> g/dL: x 1.6114
  (1 g/dL = 0.6206 mmol/L; AMA Manual of Style, SI conversion table);
- HbA1c IFCC mmol/mol -> NGSP %: 0.09148 x IFCC + 2.152 (Hoelzel et al.,
  Clin Chem 2004;50:166-74, the IFCC-NGSP master equation);
- ferritin pmol/L -> ng/mL: / 2.247 (AMA SI table); ug/L = ng/mL;
- creatinine umol/L -> mg/dL: / 88.42 (molar mass 113.12 g/mol);
- cell counts x10^9/L = x10^3/uL; a count per uL/cmm / 1000; 1 lakh = 100 x10^3;
- temperature degC -> degF: x 1.8 + 32; blood pressure kPa -> mmHg: x 7.50062 (1 mmHg = 133.322 Pa).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from momcare_platform.core.media.ocr.engine import OCRLine

# ── Rows ──────────────────────────────────────────────────────────────────────


@dataclass
class Row:
    segments: list[OCRLine]
    page: int

    @property
    def text(self) -> str:
        return normalize_text(" ".join(s.text for s in self.segments))

    @property
    def confidence(self) -> float:
        return min((s.confidence for s in self.segments), default=0.0)

    @property
    def box(self) -> list[float]:
        boxes = [s.box for s in self.segments if len(s.box) == 4]
        if not boxes:
            return []
        return [
            round(min(b[0] for b in boxes), 1),
            round(min(b[1] for b in boxes), 1),
            round(max(b[2] for b in boxes), 1),
            round(max(b[3] for b in boxes), 1),
        ]


def normalize_text(text: str) -> str:
    text = text.replace("–", "-").replace("—", "-").replace("‐", "-").replace("：", ":")
    return re.sub(r"\s+", " ", text).strip()


def group_rows(lines: Iterable[OCRLine]) -> list[Row]:
    """Segments whose vertical centres are within half a line height of each
    other are one row; a row reads left to right."""
    ordered = sorted(
        (ln for ln in lines if ln.text and ln.text.strip()),
        key=lambda ln: (ln.page, _centre(ln), ln.box[0] if ln.box else 0),
    )
    rows: list[Row] = []
    for line in ordered:
        if rows and rows[-1].page == line.page and _same_row(rows[-1], line):
            rows[-1].segments.append(line)
        else:
            rows.append(Row(segments=[line], page=line.page))
    for row in rows:
        row.segments.sort(key=lambda s: s.box[0] if s.box else 0)
    return rows


def _centre(line: OCRLine) -> float:
    return (line.box[1] + line.box[3]) / 2 if len(line.box) == 4 else 0.0


def _height(line: OCRLine) -> float:
    return (line.box[3] - line.box[1]) if len(line.box) == 4 else 0.0


def _same_row(row: Row, line: OCRLine) -> bool:
    first = row.segments[0]
    if len(first.box) != 4 or len(line.box) != 4:
        return False
    tolerance = 0.5 * min(_height(first), _height(line))
    return abs(_centre(first) - _centre(line)) <= tolerance


# ── Field result ──────────────────────────────────────────────────────────────


def _threshold() -> float:
    from django.conf import settings  # noqa: PLC0415

    return float(getattr(settings, "MOMCARE_OCR_ATTENTION_THRESHOLD", 0.75))


def make_field(value, row: Row, certainty: float, *, attention: bool = False, note: str = "") -> dict:
    confidence = round(max(0.0, min(1.0, row.confidence * certainty)), 3)
    result = {
        "value": value,
        "confidence": confidence,
        "page": row.page,
        "box": row.box,
        "needs_attention": attention or confidence < _threshold(),
        "source_text": row.text[:200],
    }
    if note:
        result["note"] = note
    return result


# ── Token fixes ───────────────────────────────────────────────────────────────

# Letters OCR commonly returns for digits, applied only inside tokens that are
# mostly digits already (so a word is never "corrected" into a number).
_DIGIT_FIXES = str.maketrans(
    {"O": "0", "o": "0", "D": "0", "I": "1", "l": "1", "|": "1", "i": "1", "S": "5", "B": "8"}
)


def fix_digits(token: str) -> str:
    core = re.sub(r"[\s\-./,:]", "", token)
    if not core:
        return token
    digits = sum(ch.isdigit() for ch in core)
    if digits * 2 < len(core):
        return token
    return token.translate(_DIGIT_FIXES)


def fix_digit_runs(text: str) -> str:
    # Only free-standing runs: the "l" ending "Jul" in "30-Jul-2026" is a
    # letter of a word, not a 1 (found on real EasyOCR output).
    return re.sub(
        r"(?<![A-Za-z])[0-9OolIiSBD|][0-9OolIiSBD|\-./,]*[0-9OolIiSBD|](?![A-Za-z])",
        lambda m: fix_digits(m.group(0)),
        text,
    )


# ── Dates ─────────────────────────────────────────────────────────────────────

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_NUMERIC_DATE = re.compile(r"(?<!\d)(\d{1,2})\s?[/\-.]\s?(\d{1,2})\s?[/\-.]\s?(\d{4}|\d{2})(?!\d)")
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_TEXT_DATE = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s\-./,]*([A-Za-z]{3,9})[\s\-./,]*(\d{4}|\d{2})(?!\d)")
_TEXT_DATE_MDY = re.compile(r"\b([A-Za-z]{3,9})[\s\-./]*(\d{1,2})(?:st|nd|rd|th)?,?[\s\-./]*(\d{4})(?!\d)")


def _year(text: str) -> tuple[int, float]:
    year = int(text)
    if len(text) == 2:
        # Two-digit years are a guess: 00-30 -> 2000s, else 1900s.
        return (2000 + year if year <= 30 else 1900 + year), 0.7
    return year, 1.0


def parse_date(text: str) -> tuple[date, float] | None:
    """The first date in ``text`` and how sure the reading is (day-first)."""
    text = fix_digit_runs(text)
    found = []
    for m in _ISO_DATE.finditer(text):
        try:
            found.append((m.start(), date(int(m.group(1)), int(m.group(2)), int(m.group(3))), 1.0))
        except ValueError:
            pass
    for m in _TEXT_DATE.finditer(text):
        month = _MONTHS.get(m.group(2).lower())
        if month:
            year, sure = _year(m.group(3))
            try:
                found.append((m.start(), date(year, month, int(m.group(1))), sure))
            except ValueError:
                pass
    for m in _TEXT_DATE_MDY.finditer(text):
        month = _MONTHS.get(m.group(1).lower())
        if month:
            try:
                found.append((m.start(), date(int(m.group(3)), month, int(m.group(2))), 0.9))
            except ValueError:
                pass
    for m in _NUMERIC_DATE.finditer(text):
        if any(m.start() <= start < m.end() for start, _d, _s in found):
            continue
        first, second = int(m.group(1)), int(m.group(2))
        year, sure = _year(m.group(3))
        try:
            if second <= 12:
                # Day first: the convention, and the only reading when first > 12.
                found.append((m.start(), date(year, second, first), sure * (1.0 if first > 12 else 0.95)))
            elif first <= 12:
                # Only month-first makes sense (e.g. 04/25/2026): read it, flag it.
                found.append((m.start(), date(year, first, second), sure * 0.6))
        except ValueError:
            pass
    if not found:
        return None
    found.sort(key=lambda item: item[0])
    return found[0][1], found[0][2]


# ── Labels ────────────────────────────────────────────────────────────────────


def _label_regex(labels: Iterable[str]) -> re.Pattern:
    # Longest first, so "date of birth" wins over "date".
    alternation = "|".join(sorted(labels, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z])(?:{alternation})(?![A-Za-z])\s*[:\-.=]?\s*", re.IGNORECASE)


@dataclass
class LabelHit:
    value: str
    row: Row
    certainty: float
    rows_used: list[Row] = field(default_factory=list)


def find_labelled(
    rows: list[Row],
    labels: Iterable[str],
    *,
    stop_labels: Iterable[str] = (),
    exclude_before: Iterable[str] = (),
    continuation_rows: int = 0,
) -> LabelHit | None:
    """The value written after a label: on the same row up to the next known
    label, or on the next row when the label stands alone (the layout of a
    CNIC, where "Name" is printed above the name). ``exclude_before`` skips a
    label preceded by one of these words ("Father Name" is not "Name")."""
    pattern = _label_regex(labels)
    stops = _label_regex(stop_labels) if stop_labels else None
    excluded = [w.lower() for w in exclude_before]
    for index, row in enumerate(rows):
        text = row.text
        for match in pattern.finditer(text):
            before = text[: match.start()].strip().lower()
            if excluded and any(before.endswith(word) for word in excluded):
                continue
            rest = text[match.end() :]
            if stops:
                stop = stops.search(rest)
                if stop:
                    rest = rest[: stop.start()]
            rest = rest.strip(" :-|")
            if rest:
                hit = LabelHit(value=rest, row=row, certainty=1.0, rows_used=[row])
                for extra in rows[index + 1 : index + 1 + continuation_rows]:
                    if (stops and stops.search(extra.text)) or pattern.search(extra.text):
                        break
                    hit.value = hit.value.rstrip(" ,") + ", " + extra.text
                    hit.rows_used.append(extra)
                return hit
            # Label alone on its row: the value is the next row (same column if split).
            if index + 1 < len(rows):
                nxt = rows[index + 1]
                value = _value_below(row, nxt, match)
                if stops:
                    stop = stops.search(value)
                    if stop and stop.start() == 0:
                        continue
                if value:
                    return LabelHit(value=value, row=nxt, certainty=0.9, rows_used=[nxt])
    return None


def _value_below(label_row: Row, value_row: Row, match: re.Match) -> str:
    """For a two-column header row ("Identity Number | Date of Birth") the value
    is the segment of the next row under the label's own segment."""
    if len(label_row.segments) > 1 and len(value_row.segments) > 1:
        offset = 0
        for seg in label_row.segments:
            seg_text = normalize_text(seg.text)
            if offset <= match.start() < offset + len(seg_text) + 1 and seg.box:
                centre = (seg.box[0] + seg.box[2]) / 2
                below = min(
                    (s for s in value_row.segments if s.box),
                    key=lambda s: abs((s.box[0] + s.box[2]) / 2 - centre),
                    default=None,
                )
                if below is not None:
                    return normalize_text(below.text)
            offset += len(seg_text) + 1
    return value_row.text


# ── Validation helpers (the same rules the forms apply) ───────────────────────


def _passes(validator: Callable, value) -> bool:
    from django.core.exceptions import ValidationError  # noqa: PLC0415

    try:
        validator(value)
    except ValidationError:
        return False
    return True


def _rules():
    from momcare_platform.core.common import validators  # noqa: PLC0415

    return validators


# ── Identity document ─────────────────────────────────────────────────────────

ID_LABELS = {
    "name": ["full name", "name", "patient name", "nom"],
    "dob": ["date of birth", "d.o.b.", "d.o.b", "dob", "birth date", "date of birth/age", "born"],
    "national_id": [
        "identity number",
        "identity no",
        "id number",
        "id no",
        "cnic no",
        "cnic",
        "nic no",
        "nic",
        "national id",
        "national identity number",
    ],
    "address": ["present address", "permanent address", "residential address", "address"],
    "phone": ["mobile no", "mobile", "cell no", "cell", "phone no", "phone", "contact no", "contact", "tel"],
}
_ID_STOPS = [
    "father name",
    "father's name",
    "husband name",
    "husband's name",
    "gender",
    "sex",
    "country of stay",
    "date of issue",
    "date of expiry",
    "holder's signature",
    "age",
    *ID_LABELS["dob"],
    *ID_LABELS["national_id"],
    *ID_LABELS["address"],
    *ID_LABELS["phone"],
]
_CNIC = re.compile(r"(?<!\d)(\d{5})\s?[-\s]\s?(\d{7})\s?[-\s]\s?(\d)(?!\d)")
_THIRTEEN = re.compile(r"(?<!\d)(\d{13})(?!\d)")
_PK_MOBILE = re.compile(r"(?<!\d)((?:\+92|0092|0)\s?3\d{2}\s?-?\s?\d{7})(?!\d)")
_PHONE = re.compile(r"(\+?\d[\d\s\-()]{6,18}\d)")


def _national_id(rows: list[Row]) -> dict | None:
    labelled = find_labelled(rows, ID_LABELS["national_id"], stop_labels=ID_LABELS["dob"])
    candidates = ([labelled.row] if labelled else []) + rows
    for row in candidates:
        text = fix_digit_runs(row.text)
        m = _CNIC.search(text)
        if m:
            return make_field(f"{m.group(1)}-{m.group(2)}-{m.group(3)}", row, 1.0)
    for row in candidates:
        m = _THIRTEEN.search(fix_digit_runs(row.text))
        if m:
            digits = m.group(1)
            return make_field(f"{digits[:5]}-{digits[5:12]}-{digits[12]}", row, 0.85)
    if labelled:
        value = re.sub(r"\s+", "", labelled.value)[:20]
        ok = _passes(_rules().validate_national_id, value)
        return make_field(value, labelled.row, 0.8 * labelled.certainty, attention=not ok)
    return None


def _split_name(full: str) -> tuple[str, str]:
    parts = full.split()
    if len(parts) == 1:
        return parts[0], ""
    return " ".join(parts[:-1]), parts[-1]


def _clean_name(value: str) -> str:
    value = re.sub(r"[^A-Za-zÀ-ɏ؀-ۿ .'\-]", " ", value)
    return re.sub(r"\s+", " ", value).strip(" .-'")


def parse_id_document(lines: list[OCRLine]) -> dict:
    rows = group_rows(lines)
    fields: dict[str, dict] = {}
    rules = _rules()

    name = find_labelled(
        rows,
        ID_LABELS["name"],
        stop_labels=_ID_STOPS,
        exclude_before=["father", "father's", "husband", "husband's", "mother", "guardian", "s/o", "d/o", "w/o"],
    )
    if name:
        full = _clean_name(name.value)
        if full:
            first, last = _split_name(full.title() if full.isupper() else full)
            # Splitting a full name into first/last is itself a guess.
            fields["first_name"] = make_field(
                first, name.row, 0.9 * name.certainty, attention=not _passes(rules.validate_person_name, first)
            )
            if last:
                fields["last_name"] = make_field(
                    last, name.row, 0.9 * name.certainty, attention=not _passes(rules.validate_person_name, last)
                )

    dob = find_labelled(rows, ID_LABELS["dob"], stop_labels=_ID_STOPS)
    if dob:
        parsed = parse_date(dob.value)
        if parsed:
            value, sure = parsed
            ok = _passes(rules.validate_date_of_birth, value)
            fields["date_of_birth"] = make_field(value.isoformat(), dob.row, sure * dob.certainty, attention=not ok)

    national_id = _national_id(rows)
    if national_id:
        fields["national_id"] = national_id

    address = find_labelled(rows, ID_LABELS["address"], stop_labels=_ID_STOPS, continuation_rows=1)
    if address:
        text = re.sub(r"\s+", " ", address.value).strip(" ,")[:200]
        # Where the line breaks fall and which part is the city is not knowable
        # from OCR alone: the whole address goes in line 1, always flagged.
        fields["address_line1"] = make_field(text, address.row, 0.7, attention=True)

    phone = find_labelled(rows, ID_LABELS["phone"], stop_labels=_ID_STOPS)
    phone_value, phone_row, sure = None, None, 0.0
    if phone:
        m = _PK_MOBILE.search(fix_digit_runs(phone.value)) or _PHONE.search(fix_digit_runs(phone.value))
        if m:
            phone_value, phone_row, sure = m.group(1).strip(), phone.row, phone.certainty
    if phone_value is None:
        for row in rows:
            m = _PK_MOBILE.search(fix_digit_runs(row.text))
            if m:
                phone_value, phone_row, sure = m.group(1).strip(), row, 0.8
                break
    if phone_value and phone_row is not None:
        ok = _passes(rules.validate_phone, phone_value)
        fields["phone"] = make_field(phone_value, phone_row, sure, attention=not ok)
    return fields


# ── Lab analytes ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Analyte:
    code: str
    label: str
    unit: str  # the platform's unit
    synonyms: tuple[str, ...]
    # compact unit key -> factor, or a callable for non-linear conversions
    units: dict = field(default_factory=dict)
    # (min, max) plausible in the platform unit, used only to guess a missing unit
    plausible: tuple[float, float] | None = None
    glucose_context: str = ""


def _hba1c_from_ifcc(value: Decimal) -> Decimal:
    return Decimal("0.09148") * value + Decimal("2.152")


def _f_from_c(value: Decimal) -> Decimal:
    return value * Decimal("1.8") + 32


_COUNT_UNITS = {
    "x10^3/ul": 1,
    "10^3/ul": 1,
    "k/ul": 1,
    "x10^9/l": 1,
    "10^9/l": 1,
    "/ul": Decimal("0.001"),
    "/cmm": Decimal("0.001"),
    "/mm3": Decimal("0.001"),
    "lakh/cmm": 100,
    "lac/cmm": 100,
    "lakh/ul": 100,
    "1,000/mm3": 1,
    "1000/mm3": 1,
    "1,000/ul": 1,
    "1000/ul": 1,
}

ANALYTES: tuple[Analyte, ...] = (
    Analyte(
        "hemoglobin",
        "Hemoglobin",
        "g/dL",
        ("haemoglobin", "hemoglobin", "haemoglobin (hb)", "hemoglobin (hb)", "hb", "hgb", "hb%", "hb level"),
        {"g/dl": 1, "gm/dl": 1, "g%": 1, "gm%": 1, "g/l": Decimal("0.1"), "mmol/l": Decimal("1.6114")},
        (2, 25),
    ),
    Analyte(
        "fasting_glucose",
        "Fasting glucose",
        "mg/dL",
        (
            "fasting blood sugar",
            "fasting blood glucose",
            "fasting plasma glucose",
            "fasting glucose",
            "glucose fasting",
            "blood glucose (f)",
            "blood glucose f",
            "glucose (f)",
            "blood sugar (f)",
            "blood sugar fasting",
            "bsf",
            "fbs",
            "fbg",
            "fpg",
        ),
        {"mg/dl": 1, "mg%": 1, "mmol/l": Decimal("18.016")},
        (20, 800),
        glucose_context="fasting",
    ),
    Analyte(
        "random_glucose",
        "Random glucose",
        "mg/dL",
        (
            "random blood sugar",
            "random blood glucose",
            "random plasma glucose",
            "random glucose",
            "glucose random",
            "blood glucose (r)",
            "blood glucose r",
            "glucose (r)",
            "blood sugar (r)",
            "blood sugar random",
            "bsr",
            "rbs",
            "rbg",
        ),
        {"mg/dl": 1, "mg%": 1, "mmol/l": Decimal("18.016")},
        (20, 800),
        glucose_context="random",
    ),
    Analyte(
        "glucose",
        "Glucose (timing not stated)",
        "mg/dL",
        ("blood glucose", "plasma glucose", "blood sugar", "glucose", "sugar"),
        {"mg/dl": 1, "mg%": 1, "mmol/l": Decimal("18.016")},
        (20, 800),
        glucose_context="unknown",
    ),
    Analyte(
        "hba1c",
        "HbA1c",
        "%",
        (
            "glycated haemoglobin",
            "glycated hemoglobin",
            "glycosylated hemoglobin",
            "glycosylated haemoglobin",
            "hba1c",
            # EasyOCR read the 1 as I ("HbAIc", synthetic report 10 Dec 2026): the row was lost.
            "hbaic",
            "hbalc",
            "a1c",
        ),
        {"%": 1, "mmol/mol": _hba1c_from_ifcc},
        (3, 20),
    ),
    Analyte(
        "ferritin",
        "Ferritin",
        "ng/mL",
        ("serum ferritin", "s. ferritin", "s ferritin", "ferritin"),
        {"ng/ml": 1, "ug/l": 1, "mcg/l": 1, "pmol/l": Decimal("1") / Decimal("2.247")},
    ),
    Analyte(
        "platelets",
        "Platelets",
        "x10^3/µL",
        ("platelet count", "platelets count", "platelets", "platelet", "plt"),
        _COUNT_UNITS,
    ),
    Analyte(
        "wbc",
        "White cell count",
        "x10^3/µL",
        (
            "total leucocyte count",
            "total leukocyte count",
            "white blood cells",
            "white blood count",
            "white cell count",
            "wbc count",
            "wbc",
            "tlc",
        ),
        _COUNT_UNITS,
    ),
    Analyte(
        "tsh",
        "TSH",
        "mIU/L",
        ("thyroid stimulating hormone", "tsh"),
        {"miu/l": 1, "uiu/ml": 1, "mu/l": 1},
    ),
    Analyte(
        "creatinine",
        "Creatinine",
        "mg/dL",
        ("serum creatinine", "s. creatinine", "s creatinine", "creatinine"),
        {"mg/dl": 1, "umol/l": Decimal("1") / Decimal("88.42")},
    ),
    # Vital signs a report can print (a hospital summary, a discharge sheet). Each lands in
    # the one reading a Verify makes (labs/services.READING_FIELD) and is scored like any
    # other reading. Plausibility is the platform's VITAL_LIMITS, only used here to flag.
    # Blood pressure is read as a pair (see _blood_pressure); these two serve a report that
    # prints the numbers on separate rows.
    Analyte(
        "systolic_bp",
        "Systolic BP",
        "mmHg",
        ("systolic blood pressure", "systolic pressure", "systolic bp", "systolic", "sbp"),
        {"mmhg": 1, "kpa": Decimal("7.50062")},
        (50, 300),
    ),
    Analyte(
        "diastolic_bp",
        "Diastolic BP",
        "mmHg",
        ("diastolic blood pressure", "diastolic pressure", "diastolic bp", "diastolic", "dbp"),
        {"mmhg": 1, "kpa": Decimal("7.50062")},
        (20, 200),
    ),
    Analyte(
        "heart_rate",
        "Heart rate",
        "bpm",
        ("heart rate", "pulse rate", "pulse", "hr"),
        {"bpm": 1, "beats/min": 1, "beats/minute": 1, "beatspermin": 1, "/min": 1, "/minute": 1},
        (20, 250),
    ),
    Analyte(
        "respiratory_rate",
        "Respiratory rate",
        "/min",
        ("respiratory rate", "respiration rate", "resp. rate", "resp rate", "rr"),
        {"/min": 1, "/minute": 1, "breaths/min": 1, "breaths/minute": 1, "breathspermin": 1, "br/min": 1, "cpm": 1},
        (4, 60),
    ),
    Analyte(
        "temperature",
        "Temperature",
        "°F",
        ("body temperature", "temperature", "temp"),
        {
            "°f": 1,
            "f": 1,
            "of": 1,
            "degf": 1,
            "°c": _f_from_c,
            "c": _f_from_c,
            "oc": _f_from_c,
            "degc": _f_from_c,
        },
        (80, 115),
    ),
    Analyte(
        "spo2",
        "SpO2",
        "%",
        ("oxygen saturation", "o2 saturation", "spo2", "sp02", "spo₂"),
        {"%": 1, "percent": 1},
        (50, 100),
    ),
)
ANALYTES_BY_CODE = {a.code: a for a in ANALYTES}

_SYNONYMS = sorted(
    ((syn, analyte) for analyte in ANALYTES for syn in analyte.synonyms),
    key=lambda pair: len(pair[0]),
    reverse=True,
)
_SYNONYM_PATTERNS = [
    (re.compile(r"^\W*(?:\d{1,2}[.)]\s*)?" + re.escape(syn) + r"(?![a-z0-9])", re.IGNORECASE), analyte)
    for syn, analyte in _SYNONYMS
]


_COUNT_LOOKALIKE = re.compile(r"^(x?)1[0o][\^ae]([39il])[/il](l|ul)$")


def _count_unit(match: re.Match) -> str:
    # The exponent itself read as a letter ("X1OAIIL" for x10^9/L, 10 Dec 2026): per litre is
    # 10^9, per microlitre 10^3 -- the two the table holds, and the same number either way.
    exponent = match.group(2)
    if exponent in "il":
        exponent = "9" if match.group(3) == "l" else "3"
    return f"{match.group(1)}10^{exponent}/{match.group(3)}"


def unit_key(raw: str) -> str:
    """A unit as printed -> the compact key the tables above use."""
    text = raw.strip().lower().replace("μ", "u").replace("µ", "u").replace("cumm", "cmm").replace("c.mm", "cmm")
    text = re.sub(r"\s+", "", text)
    text = text.replace("10e9", "10^9").replace("10*9", "10^9").replace("10⁹", "10^9").replace("x109", "x10^9")
    text = text.replace("10e3", "10^3").replace("10*3", "10^3").replace("10³", "10^3").replace("x103", "x10^3")
    text = text.replace("lacs", "lac").replace("lakhs", "lakh").replace("/mm³", "/mm3")
    text = text.replace("×", "x")
    # A cell count's exponent as EasyOCR misreads it: the 0 read as the letter o and
    # the ^ as "a" or "e" ("X1OA9/L" on a synthetic CBC). Only the whole unit, and
    # only 10^3 or 10^9 per L/uL, so nothing else can be turned into a count.
    text = _COUNT_LOOKALIKE.sub(_count_unit, text)
    # "/" lost altogether ("mg dL" in the spike). A "/" read as "l" or "I" is _known_unit's.
    fixes = {"mgdl": "mg/dl", "gdl": "g/dl", "gmdl": "g/dl"}
    return fixes.get(text, text)


_SLASH_LOOKALIKES = "lLiI|"
_SWAP = {"l": "i", "L": "I", "i": "l", "I": "L", "|": "|"}


def _known_unit(analyte: Analyte, printed: str) -> str | None:
    """``printed`` as a unit this analyte's table knows, with a "/" that EasyOCR read as
    "l", "I" or "|" put back ("nglmL" = ng/mL, "mlUIL" = mIU/L, "Imin" = /min; all seen on a
    synthetic report, 10 Dec 2026, each thrown away as "unit not read"). Only a unit of THIS
    test is ever accepted, so a stray letter cannot turn into some other unit. The text
    returned is the unit as read with those letters put right ("miU/L"), which the
    conversion then reads like any printed unit."""
    if analyte.units.get(unit_key(printed)) is not None:
        return printed
    spots = [i for i, ch in enumerate(printed) if ch in _SLASH_LOOKALIKES]
    if not spots or len(spots) > 4 or "/" in printed:
        return None
    for slash in spots:
        others = [i for i in spots if i != slash]
        for mask in range(1 << len(others)):  # each other l/I may itself be an I/l
            chars = list(printed)
            chars[slash] = "/"
            for bit, i in enumerate(others):
                if mask >> bit & 1:
                    chars[i] = _SWAP[chars[i]]
            if analyte.units.get(unit_key("".join(chars))) is not None:
                return "".join(chars)
    return None


_VALUE = re.compile(r"(?<![\w.])([<>]?)\s*(\d+(?:[.,]\d+)?)(?![\w])")
_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)")
_FLAG = re.compile(r"^\s*(?:\*|h|l|high|low)\b", re.IGNORECASE)


def _decimal(text: str) -> Decimal | None:
    text = text.strip()
    if re.fullmatch(r"\d{1,3}(,\d{3})+", text):
        text = text.replace(",", "")  # thousands separator
    else:
        text = text.replace(",", ".")  # decimal comma
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def num_str(value: Decimal) -> str:
    """10.20 -> "10.2", 250.00 -> "250" (never "2.5E+2")."""
    return format(value.normalize(), "f")


def convert(analyte: Analyte, value: Decimal, unit: str | None) -> tuple[Decimal, float, str] | None:
    """``value`` in ``unit`` -> (value in the platform unit, certainty, note).
    None when the unit is known to be wrong for this analyte."""
    if unit:
        key = unit_key(unit)
        factor = analyte.units.get(key)
        if factor is None:
            return None
        if callable(factor):
            return _quantize(factor(value)), 1.0, ""
        if analyte.units is _COUNT_UNITS and key in ("/ul", "/cmm", "/mm3") and value < 1000:
            # "250 /cmm" cannot be a platelet count; the x10^3 was dropped.
            return _quantize(value), 0.5, "unit looks wrong for the value"
        return _quantize(value * Decimal(str(factor))), 1.0, ""
    # No unit printed (or not read): assume the platform unit when the value
    # fits it; for glucose a small number is mmol/L. Always flagged.
    if analyte.unit == "mg/dL" and analyte.code.endswith("glucose") and value < 35:
        return _quantize(value * Decimal("18.016")), 0.5, "unit not read; assumed mmol/L"
    if analyte.code == "temperature" and Decimal(30) <= value <= Decimal(45):
        return _quantize(_f_from_c(value)), 0.5, "unit not read; assumed °C"
    if analyte.plausible and not (analyte.plausible[0] <= value <= analyte.plausible[1]):
        return _quantize(value), 0.4, "unit not read; value outside the usual range for the platform unit"
    return _quantize(value), 0.6, f"unit not read; assumed {analyte.unit}"


# "Hemoglobin A1c", "Hb A1c", "Hgb-A1C" (and "Alc", the 1 read as an l) are the
# blood-sugar test, not the haemoglobin count: a row that opens with a haemoglobin
# word and goes on to say A1c is HbA1c. Left alone, "Hemoglobin A1c 6.2 %" came out as
# haemoglobin 6.2 g/dL, a severe-anaemia reading that was never measured.
# Review batch 41: also "Hemoglobin (HbA1c)", "Hemoglobin, A1c" and "Haemoglobin,
# glycated/glycosylated" -- each came out as a haemoglobin count before.
_A1C_AFTER_HB = re.compile(
    r"^[\s\-\u2013:(,]*(?:(?:hb|hgb)\s?)?(?:a\s?[1lI]\s?c(?![A-Za-z0-9])|glyc(?:at|osylat)ed\b)\s*\)?",
    re.IGNORECASE,
)


def _resolve_a1c(analyte: Analyte, rest: str) -> tuple[Analyte, str]:
    if analyte.code == "hemoglobin":
        a1c = _A1C_AFTER_HB.match(rest)
        if a1c:
            return ANALYTES_BY_CODE["hba1c"], rest[a1c.end() :]
    return analyte, rest


# The timing printed AFTER a generic glucose name: "Blood Glucose (Random)", "Blood Sugar - Fasting",
# "Glucose (F)". The longest name at the start of the row is "blood glucose", so without this the
# value was filed as timing not stated although the report says which it is. A bare R or F counts
# only in brackets: a lone letter beside the name is too easily something else.
_GLUCOSE_TIMING_AFTER = re.compile(
    r"^[\s\-–:,]*(?:[(\[]\s*(?P<letter>[rf])\s*[)\]]|[(\[]?\s*(?P<word>random|fasting)(?![a-z0-9])\s*[)\]]?)",
    re.IGNORECASE,
)
_GLUCOSE_TIMING = {
    "r": "random_glucose",
    "random": "random_glucose",
    "f": "fasting_glucose",
    "fasting": "fasting_glucose",
}


def _resolve_glucose_timing(analyte: Analyte, rest: str) -> tuple[Analyte, str]:
    if analyte.code == "glucose":
        timing = _GLUCOSE_TIMING_AFTER.match(rest)
        if timing:
            word = (timing.group("letter") or timing.group("word")).lower()
            return ANALYTES_BY_CODE[_GLUCOSE_TIMING[word]], rest[timing.end() :]
    return analyte, rest


def _resolve(analyte: Analyte, rest: str) -> tuple[Analyte, str]:
    """What follows the matched name can change which test it is (HbA1c after Hb, the glucose timing)."""
    return _resolve_glucose_timing(*_resolve_a1c(analyte, rest))


def match_analyte(text: str) -> tuple[Analyte, str] | None:
    lowered = text.lower()
    for pattern, analyte in _SYNONYM_PATTERNS:
        m = pattern.match(lowered)
        if m:
            return _resolve(analyte, text[m.end() :])
    return None


# The letters OCR swaps for one another inside a word (i, l, 1 and | look alike;
# so do o and 0): "Hemogiobin" for "Hemoglobin". Every one maps to one letter and
# the mapping keeps the length, so a match position in the folded text is the same
# position in the original. Only used by the second, flagged pass below.
_FOLD = str.maketrans({"i": "l", "1": "l", "|": "l", "!": "l", "0": "o"})
# Only names long enough that a one-letter slip cannot turn another word into
# them: "hb", "plt" or "tsh" are never matched this way.
_LOOSE_MIN_LENGTH = 7
_LOOSE_PATTERNS = [
    (re.compile(r"^\W*(?:\d{1,2}[.)]\s*)?" + re.escape(syn.translate(_FOLD)) + r"(?![a-z0-9])"), analyte)
    for syn, analyte in _SYNONYMS
    if len(syn) >= _LOOSE_MIN_LENGTH
]


def match_analyte_loosely(text: str) -> tuple[Analyte, str, str] | None:
    """The same, tolerating those letter swaps. Returns (analyte, rest, the label as
    printed). The caller must flag the result for a person to check."""
    folded = text.lower().translate(_FOLD)
    for pattern, analyte in _LOOSE_PATTERNS:
        m = pattern.match(folded)
        if m:
            printed = text[: m.end()].strip(" \t\u2022*-:|")
            resolved, rest = _resolve(analyte, text[m.end() :])
            return resolved, rest, printed
    return None


# Words and units only a lab report prints. Used to stop reading early when the
# first page shows none of them and no known test name either.
_LAB_SIGNS = re.compile(
    r"\b(g/dl|mg/dl|mmol/l|iu/ml|miu/l|uiu/ml|ng/ml|cells/(?:cu)?mm|/cmm|x\s?10|laborator|pathology|"
    r"specimen|reference range|normal range|ref\.? range|biological reference|haemat|hemat)",
    re.IGNORECASE,
)


def looks_like_lab_report(texts: list[str]) -> bool:
    """Whether any of these lines shows a test this system reads, or a word or
    unit only a lab report prints. False means: not a lab report at all."""
    for text in texts:
        if match_analyte(text) or match_analyte_loosely(text) or _LAB_SIGNS.search(text):
            return True
    return False


_RESULT_HEADER = re.compile(r"^(result|results|value|observed( value)?|your value)$", re.IGNORECASE)


def result_column(rows: list[Row]) -> tuple[float, float] | None:
    """The x-range of a table's "Result" column, when the report has a header
    row naming it. A value is then read only from that column: when EasyOCR
    misses the result cell, the next number on the row is the reference range,
    and reading that as her value would be worse than reading nothing."""
    for row in rows:
        for seg in row.segments:
            if len(seg.box) == 4 and _RESULT_HEADER.match(normalize_text(seg.text).strip(" :")):
                width = max(seg.box[2] - seg.box[0], 60.0)
                return seg.box[0] - width, seg.box[2] + width
    return None


def _from_result_column(row: Row, column: tuple[float, float]) -> str | None:
    """The row's text from the first numeric segment inside the Result column."""
    for index, seg in enumerate(row.segments):
        if index == 0 or len(seg.box) != 4:
            continue
        centre = (seg.box[0] + seg.box[2]) / 2
        if column[0] <= centre <= column[1] and re.search(r"\d", fix_digit_runs(seg.text)):
            return " ".join(normalize_text(s.text) for s in row.segments[index:])
    return None


_RANGE_HEADER = re.compile(
    r"^(?:(?:biological\s+)?ref(?:erence)?\.?(?:\s*(?:range|ranges|interval|values?))?|normal\s+(?:range|ranges|values?))$",
    re.IGNORECASE,
)
_NUMBER_CELL = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def range_column(rows: list[Row]) -> float | None:
    """Where a table's "Reference Range" column starts, when the report has a header naming it."""
    for row in rows:
        for seg in row.segments:
            if len(seg.box) == 4 and _RANGE_HEADER.match(normalize_text(seg.text).strip(" :")):
                return seg.box[0]
    return None


def _split_range(row: Row, starts_at: float) -> tuple[str, str] | None:
    """A reference range EasyOCR read as two cells, its dash lost ("70", "140" for "70 - 140").
    Only the numeric cells under the range header count, exactly two of them, low before high;
    anything else is left unread rather than guessed."""
    numbers = []
    for seg in row.segments[1:]:
        if len(seg.box) != 4 or (seg.box[0] + seg.box[2]) / 2 < starts_at:
            continue
        cell = _NUMBER_CELL.match(fix_digit_runs(normalize_text(seg.text)))
        if cell:
            numbers.append(cell.group(1))
    if len(numbers) != 2:
        return None
    low, high = _decimal(numbers[0]), _decimal(numbers[1])
    if low is None or high is None or low >= high:
        return None
    return numbers[0], numbers[1]


# ── Columns that are moments, not results ─────────────────────────────────────
# A hospital summary prints each test once per moment ("Admission", "Discharge"), and its
# header row names the columns. The value kept for a row is the LATEST one printed (the
# rank below, then the right-most) and the others are quoted in the row's note, so the
# clinician sees what was left out and which column the number came from. A report with
# no such header is read exactly as before.
_MOMENT_RANK = {
    "admission": 0,
    "admit": 0,
    "initial": 0,
    "baseline": 0,
    "previous": 0,
    "prior": 0,
    "follow-up": 1,
    "current": 2,
    "latest": 2,
    "final": 2,
    "discharge": 3,
}
_MOMENT_HEADER = re.compile(
    r"^(?:on |at )?(admission|admit|initial|baseline|previous|prior|follow[\s-]?up|current|latest|final|discharge)$",
    re.IGNORECASE,
)
_MERGED_CELL = re.compile(r"^\s*[<>]?\d+(?:[.,]\d+)?(?:\s+[<>]?\d+(?:[.,]\d+)?)+\s*$")
_RANGE_CELL = re.compile(r"^\s*\d+(?:\.\d+)?\s*(?:-|to)\s*\d+(?:\.\d+)?\s*$")


@dataclass(frozen=True)
class MomentColumn:
    label: str  # as printed, "Admission"
    rank: int
    left: float
    centre: float


def moment_columns(rows: list[Row]) -> list[MomentColumn]:
    """The report's moment columns from the first row that names at least two."""
    for row in rows:
        found: list[MomentColumn] = []
        for seg in row.segments:
            if len(seg.box) != 4:
                continue
            printed = normalize_text(seg.text).strip(" :")
            match = _MOMENT_HEADER.match(printed)
            if match:
                key = re.sub(r"follow[\s-]?up", "follow-up", match.group(1).lower())
                found.append(
                    MomentColumn(printed.capitalize(), _MOMENT_RANK[key], seg.box[0], (seg.box[0] + seg.box[2]) / 2)
                )
        if len(found) >= 2 and len({round(c.left) for c in found}) == len(found):
            return sorted(found, key=lambda c: c.left)
    return []


def _latest(columns: list[MomentColumn]) -> MomentColumn:
    return max(columns, key=lambda c: (c.rank, c.left))


def _cells_by_column(row: Row, columns: list[MomentColumn]) -> list[tuple[MomentColumn, str, bool]]:
    """The row's number cells (everything after the label), each handed to the nearest
    column header: (column, text, merged). Two numbers read as one cell ("14.6 8.5") are
    "merged": the later is kept and the row is flagged, since which column is which is lost."""
    cells: dict[int, tuple[str, bool]] = {}
    for seg in row.segments[1:]:
        text = normalize_text(seg.text)
        if len(seg.box) != 4 or not re.search(r"\d", fix_digit_runs(text)) or _RANGE_CELL.match(fix_digit_runs(text)):
            continue
        centre = (seg.box[0] + seg.box[2]) / 2
        index = min(
            range(len(columns)),
            key=lambda i: min(abs(centre - columns[i].centre), abs(seg.box[0] - columns[i].left)),
        )
        merged = bool(_MERGED_CELL.match(fix_digit_runs(text)))
        cells.setdefault(index, (fix_digit_runs(text).split()[-1] if merged else text, merged))
    return [(columns[i], *cells[i]) for i in sorted(cells)]


# ── Vital signs a report can print ────────────────────────────────────────────

_VITAL_CODES = frozenset({"systolic_bp", "diastolic_bp", "heart_rate", "respiratory_rate", "temperature", "spo2"})
# A label that only STARTS like a vital: "Pulse pressure", "Heart rate variability", the
# baby's heart rate. The number beside one of these is not her vital.
# Review batch 56: a haemoglobin electrophoresis row ("Hb A2 2.8 %", "Hb-S 12 %", "Hemoglobin F
# 0.5 %") names a haemoglobin TYPE as a share of the whole, never her haemoglobin count. Read as one,
# "Hb A2 2.8" was proposed as haemoglobin 2.8 g/dL (severe anaemia) and "Hb S 12" as a normal 12.
# Such a row is left unread, like "Hemoglobin A1c" before _resolve_a1c.
_HB_VARIANT = re.compile(
    r"^[\s\-\u2013:(,]*(?:a\s?[12]|[asfcedh]|electrophoresis|variants?|fractions?)(?![a-z0-9])",
    re.IGNORECASE,
)
# Review batch 56: the hours or minutes of a glucose timed after a load or a meal ("Glucose 1 hour
# 180 mg/dL", "Blood Sugar 2 hrs after meal 160") were taken as her value: "1 hour" -> 1, read as mmol/L
# -> 18 mg/dL, a severe low she never had, and the printed 180 lost. That number is skipped; the value
# after it is read and, as before, filed with its timing not stated.
_TIMING_UNIT = re.compile(r"\s*(?:h|hrs?|hours?|mins?|minutes)(?![a-z])", re.IGNORECASE)


_NOT_HER_VITAL = re.compile(
    r"^\W*(?:variab|pressure\b|interval|ox(?:\b|im|y)|\(?\s*(?:fetal|foetal|fetus|baby))", re.IGNORECASE
)
# "Blood pressure" names two numbers, so it is not an analyte of its own: the pair is read
# from the value, and a row that prints only one number under it is left unread.
_BP_LABEL = re.compile(r"^\W*(?:\d{1,2}[.)]\s*)?(?:blood\s+pressure|b\.?\s?p\.?)(?![a-z0-9])", re.IGNORECASE)
_BP_PAIR = re.compile(r"(?<![\d./])(\d{2,3})\s*/\s*(\d{2,3})(?![\d./])")
# "Hemoglobin (g/dl) 14.6": the unit is in the label's brackets, not after the number.
_LABEL_UNIT = re.compile(r"^\s*\(([^()]{1,24})\)\s*")


def _blood_pressure(row: Row, rest: str, *, label_unit: str, notes: list[str], attention: bool) -> list[dict]:
    """ "236/109" -> two results (systolic, diastolic), both flagged when either number is
    outside the platform's plausible limits or the lower one is not the smaller."""
    pair = _BP_PAIR.search(rest)
    if pair is None:
        return []
    parts = (
        (ANALYTES_BY_CODE["systolic_bp"], Decimal(pair.group(1))),
        (ANALYTES_BY_CODE["diastolic_bp"], Decimal(pair.group(2))),
    )
    problems = []
    for analyte, value in parts:
        low, high = analyte.plausible or (0, 10**6)
        if not low <= value <= high:
            problems.append(f"{analyte.label} {num_str(value)} is outside {low}-{high} mmHg")
    if parts[0][1] <= parts[1][1]:
        problems.append("the second number is not lower than the first")
    note = "; ".join([*notes, *(f"check the numbers: {p}" for p in problems[:1])])
    results = []
    for analyte, value in parts:
        field_ = make_field(num_str(value), row, 1.0, attention=attention or bool(problems), note=note)
        field_.update(
            {
                "analyte": analyte.code,
                "label": analyte.label,
                "unit": analyte.unit,
                "original_value": num_str(value),
                "original_unit": label_unit,
                "reference_low": None,
                "reference_high": None,
                "reference_text": "",
            }
        )
        results.append(field_)
    return results


def parse_result_rows(
    row: Row,
    column: tuple[float, float] | None = None,
    moments: list[MomentColumn] | None = None,
    ranges_at: float | None = None,
) -> list[dict]:
    """One result for a test row; two for a blood-pressure pair; none for anything else."""
    misread_label = ""
    bp_rest = None
    blood_pressure = _BP_LABEL.match(row.text)
    if blood_pressure:
        bp_rest = row.text[blood_pressure.end() :]
        analyte, rest = ANALYTES_BY_CODE["systolic_bp"], bp_rest
    else:
        matched = match_analyte(row.text)
        if matched is None:
            loose = match_analyte_loosely(row.text)
            if loose is None:
                return []
            matched, misread_label = (loose[0], loose[1]), loose[2]
        analyte, rest = matched
        if analyte.code in _VITAL_CODES and _NOT_HER_VITAL.match(rest):
            return []
        if analyte.code == "hemoglobin" and _HB_VARIANT.match(rest):
            return []
    label_unit = ""
    bracket = _LABEL_UNIT.match(rest)
    if bracket:
        inner = bracket.group(1)
        if analyte.units.get(unit_key(inner)) is not None:
            label_unit, rest = inner, rest[bracket.end() :]
        elif re.search(r"\d", inner):
            rest = rest[bracket.end() :]  # a unit the table does not know ("1,000/mm3"), never her number
    notes: list[str] = []
    attention = False
    cells = _cells_by_column(row, moments) if moments and len(row.segments) > 1 else []
    if moments and cells:
        chosen, rest, merged = max(cells, key=lambda c: (c[0].rank, c[0].left))
        others = [f"{col.label} {text}" for col, text, _ in cells if col is not chosen]
        if others:
            notes.append(f"{chosen.label} column used; also printed: {', '.join(others)}")
        elif chosen is not _latest(moments):
            notes.append(f"only the {chosen.label} column has a value")
        if merged:
            attention = True
            notes.append("two values were read as one cell; check which column is which")
    elif column is not None and len(row.segments) > 1:
        in_column = _from_result_column(row, column)
        if in_column is None:
            return []
        rest = in_column
    rest = fix_digit_runs(rest.strip(" :-|"))
    if bp_rest is not None:
        return _blood_pressure(row, rest, label_unit=label_unit, notes=notes, attention=attention)
    rest = re.sub(r"^\(\s*[a-z]\s*\)\s*", "", rest, flags=re.IGNORECASE)  # "(F)" left over
    value_match = _VALUE.search(rest)
    while value_match is not None and analyte.code.endswith("glucose") and _TIMING_UNIT.match(rest, value_match.end()):
        value_match = _VALUE.search(rest, value_match.end())
    if value_match is None:
        return []
    original = _decimal(value_match.group(2))
    if original is None:
        return []
    qualifier = value_match.group(1)
    after = rest[value_match.end() :]
    if re.match(r"\s*(?:-|to)\s*\d", after):
        # "13 - 150": the first number is the low end of the reference range,
        # so the result itself was not read (EasyOCR drops some lone digits).
        # Better no value than the range's low end passed off as hers.
        return []
    flag = _FLAG.match(after)
    if flag:
        after = after[flag.end() :]
    unit = None
    # The unit is whatever stands before the next number or bracket (the
    # reference range); the longest run of words the analyte's table knows wins,
    # spaces ignored ("mg dL" as read in the spike = mg/dL).
    # A count unit printed without its "x" ("245 10^9/L") starts with a digit but is
    # the unit, not the range.
    head = re.split(r"\s(?=[<>]?\d)(?!1[0oO][\^aAeE*]?[39⁹³]\s*/)|\(", after, maxsplit=1)[0]
    tokens = head.split()
    for size in range(len(tokens), 0, -1):
        candidate = " ".join(tokens[:size])
        known = _known_unit(analyte, candidate)
        if known is not None:
            unit = known
            after = after[after.find(candidate) + len(candidate) :]
            break
    if unit is None and label_unit:
        unit = label_unit
    converted = convert(analyte, original, unit)
    if converted is None:
        return []
    value, certainty, note = converted
    if qualifier:
        certainty = min(certainty, 0.5)
        note = note or f"printed as {qualifier}{original}"

    ref_low = ref_high = None
    ref_text = ""
    range_match = _RANGE.search(after)
    split = None if range_match or ranges_at is None else _split_range(row, ranges_at)
    if range_match or split:
        if range_match:
            ref_text, low_text, high_text = range_match.group(0), range_match.group(1), range_match.group(2)
        elif split is not None:
            low_text, high_text = split
            ref_text = f"{low_text} - {high_text}"
        low, high = _decimal(low_text), _decimal(high_text)
        if low is not None and high is not None:
            low_conv, high_conv = convert(analyte, low, unit), convert(analyte, high, unit)
            if low_conv and high_conv:
                ref_low, ref_high = low_conv[0], high_conv[0]
    if analyte.plausible and not (analyte.plausible[0] <= value <= analyte.plausible[1]):
        attention, note = True, note or "outside the plausible range; check the value and unit"
    if notes:
        note = "; ".join([note, *notes]) if note else "; ".join(notes)
    if misread_label:
        # The test name did not match as printed; it matched once look-alike letters were
        # treated as equal. A person confirms it is the test they expect.
        certainty = min(certainty, 0.5)
        attention = True
        note = f'test name read as "{misread_label}"' + (f"; {note}" if note else "")
    result = make_field(num_str(value), row, certainty, attention=attention, note=note)
    result.update(
        {
            "analyte": analyte.code,
            "label": analyte.label,
            "unit": analyte.unit,
            "original_value": f"{qualifier}{original}",
            "original_unit": unit or "",
            "reference_low": num_str(ref_low) if ref_low is not None else None,
            "reference_high": num_str(ref_high) if ref_high is not None else None,
            "reference_text": ref_text,
        }
    )
    if analyte.glucose_context:
        result["glucose_context"] = analyte.glucose_context
    return [result]


_COLLECTED_LABELS = [
    "sample collected on",
    "sample collected",
    "sample collection date",
    "collection date",
    "collected on",
    "collected",
    "specimen collected",
    "date of collection",
    "sample date",
    "sampling date",
]
_REPORTED_LABELS = ["reported on", "report date", "reported", "date of report"]


def parse_lab_report(lines: list[OCRLine]) -> dict:
    rows = group_rows(lines)
    results: list[dict] = []
    seen: set[str] = set()
    column = result_column(rows)
    moments = moment_columns(rows)
    ranges_at = range_column(rows)
    for row in rows:
        for result in parse_result_rows(row, column, moments, ranges_at):
            if result["analyte"] in seen:
                continue
            seen.add(result["analyte"])
            results.append(result)
    fields: dict = {"results": results}

    collected = None
    for labels, certainty in ((_COLLECTED_LABELS, 1.0), (_REPORTED_LABELS, 0.6), (["date"], 0.5)):
        hit = find_labelled(rows, labels)
        parsed = parse_date(hit.value) if hit else None
        if hit and parsed:
            value, sure = parsed
            # One day of slack, as the server's date rules (validators.check_not_future): the
            # server's day is UTC's, and a report collected today in Pakistan, read before
            # 5 AM there, was flagged "in the future" (11 Dec 2026).
            future = value > date.today() + timedelta(days=1)
            collected = make_field(
                value.isoformat(),
                hit.row,
                sure * certainty * hit.certainty,
                attention=future,
                note="in the future"
                if future
                else ("collection date not printed; this is the report date" if certainty < 1 else ""),
            )
            break
    if collected:
        fields["collected_on"] = collected

    # Review batch 41: "Test Name | Result | Unit" (the results table's header),
    # "Doctor Name" or "Lab Name" is not her name. Read as hers, "Result Unit
    # Reference Range" shared no word with her name and the check sent a good
    # report back as someone else's.
    name = find_labelled(
        rows,
        ["patient name", "patient's name", "name"],
        stop_labels=["age", "sex", "gender", "mr no", "mrn", "dob", "result"],
        exclude_before=[
            "test",
            "investigation",
            "doctor",
            "doctor's",
            "dr",
            "dr.",
            "consultant",
            "referring",
            "referred by",
            "lab",
            "laboratory",
            "hospital",
            "father",
            "father's",
            "husband",
            "husband's",
            "sample",
            "specimen",
        ],
    )
    if name and _clean_name(name.value):
        # Shown beside her record so the clinician can see the report is hers.
        fields["patient_name"] = make_field(_clean_name(name.value), name.row, name.certainty)
    return fields


# ── Previous pregnancy record ─────────────────────────────────────────────────

_PREG_STOPS = [
    "lmp",
    "l.m.p",
    "edd",
    "e.d.d",
    "edc",
    "blood group",
    "age",
    "name",
    "gravida",
    "para",
    "g",
    "hb",
]
# Digits may come back as letters here ("G1 PO", "64 Pl" for G4 P1 on real
# EasyOCR output), so the pattern takes O/o/l/I as digits and a 6 for the G;
# those readings are less certain and say so.
_GP = re.compile(
    r"(?<![A-Za-z0-9])([G6])\s*[-:]?\s*([0-9OolI]{1,2})\s*,?\s*P\s*[-:]?\s*([0-9OolI]{1,2})"
    r"(?:\s*\+\s*(\d{1,2}))?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_BLOOD = re.compile(
    r"(?<![A-Za-z])(AB|A|B|O|0)\s*(?:rh\s*)?(\+\s*ve|-\s*ve|\+|-|positive|negative|pos|neg|\(\+\)|\(-\))",
    re.IGNORECASE,
)
_USG = re.compile(r"\b(usg|u/s|ultrasound|ultra sound|sonograph\w*|scan)\b", re.IGNORECASE)
_RISK_FACTORS = {
    "pregnancy.previous_c_section": [
        "previous c-section",
        "previous c section",
        "previous caesarean",
        "previous cesarean",
        "previous lscs",
        "prev lscs",
        "prev. lscs",
        "prev c/s",
    ],
    "pregnancy.previous_preeclampsia": ["previous pre-eclampsia", "previous preeclampsia", "previous pet", "prev pet"],
    "pregnancy.previous_gestational_diabetes": ["previous gdm", "previous gestational diabetes", "prev gdm"],
    "pregnancy.previous_preterm_birth": ["previous preterm birth", "previous preterm", "prev preterm"],
    "pregnancy.chronic_hypertension": ["chronic hypertension", "hypertension", "htn"],
    "pregnancy.diabetes": ["diabetes mellitus", "diabetes", "dm"],
    "pregnancy.multiple_pregnancy": ["multiple pregnancy", "twin pregnancy", "twins"],
}
_YES = {"yes", "y", "positive", "present", "+", "+ve"}
_NO = {"no", "n", "negative", "absent", "nil", "none", "-", "-ve"}


def normalize_blood_group(text: str) -> tuple[str, float] | None:
    m = _BLOOD.search(text)
    if not m:
        return None
    group = "O" if m.group(1) in ("0", "o") else m.group(1).upper()
    sign_text = m.group(2).lower().replace(" ", "")
    sign = "+" if sign_text.startswith(("+", "pos", "(+")) else "-"
    return f"{group}{sign}", 0.9 if m.group(1) == "0" else 1.0


def parse_pregnancy_record(lines: list[OCRLine]) -> dict:
    rows = group_rows(lines)
    fields: dict[str, dict] = {}
    rules = _rules()

    lmp = find_labelled(
        rows, ["last menstrual period", "l.m.p.", "l.m.p", "lmp", "last period"], stop_labels=_PREG_STOPS
    )
    if lmp and (parsed := parse_date(lmp.value)):
        value, sure = parsed
        ok = _passes(rules.validate_lmp, value)
        fields["pregnancy.lmp"] = make_field(value.isoformat(), lmp.row, sure * lmp.certainty, attention=not ok)

    edd = find_labelled(
        rows,
        ["expected date of delivery", "estimated date of delivery", "e.d.d.", "e.d.d", "edd", "edc", "due date"],
        # Not "lmp": "EDD by LMP: 24/03/2027" names its method, it is not a new label.
        stop_labels=["blood group", "gravida", "hb"],
    )
    if edd and (parsed := parse_date(edd.value)):
        value, sure = parsed
        fields["pregnancy.edd"] = make_field(value.isoformat(), edd.row, sure * edd.certainty)
        row_text = edd.row.text
        if _USG.search(row_text):
            fields["pregnancy.edd_source"] = make_field("ultrasound", edd.row, 1.0)
        elif re.search(r"\blmp\b", row_text, re.IGNORECASE):
            fields["pregnancy.edd_source"] = make_field("lmp", edd.row, 0.9)
        else:
            title = next((r for r in rows[:4] if _USG.search(r.text)), None)
            if title is not None:
                # The report as a whole is an ultrasound report: its EDD is scan-dated.
                fields["pregnancy.edd_source"] = make_field("ultrasound", title, 0.8)

    for row in rows:
        m = _GP.search(row.text)
        if m:
            gravida_text, para_text = m.group(2), m.group(3)
            gravida = int(gravida_text.translate(_DIGIT_FIXES))
            para = int(para_text.translate(_DIGIT_FIXES))
            exact = m.group(1).upper() == "G" and (gravida_text + para_text).isdigit()
            sure = 1.0 if exact else 0.7
            ok = not rules.check_gravida_para(gravida, para)
            fields["pregnancy.gravida"] = make_field(gravida, row, sure, attention=not ok)
            fields["pregnancy.para"] = make_field(para, row, sure, attention=not ok)
            break
    if "pregnancy.gravida" not in fields:
        gravida_hit = find_labelled(rows, ["gravida", "gravidity"], stop_labels=["para", "parity"])
        para_hit = find_labelled(rows, ["para", "parity"], stop_labels=["gravida", "abortion", "living"])
        for key, hit in (("pregnancy.gravida", gravida_hit), ("pregnancy.para", para_hit)):
            if hit and (m := re.match(r"\s*(\d{1,2})", fix_digit_runs(hit.value))):
                fields[key] = make_field(int(m.group(1)), hit.row, hit.certainty)
        if "pregnancy.gravida" not in fields:
            primi = next((r for r in rows if re.search(r"\bprimi(gravida)?\b", r.text, re.IGNORECASE)), None)
            if primi is not None:
                fields["pregnancy.gravida"] = make_field(1, primi, 0.8)
                fields["pregnancy.para"] = make_field(0, primi, 0.8)

    blood = find_labelled(rows, ["blood group", "b. group", "blood type", "bg"], stop_labels=_PREG_STOPS)
    if blood and (parsed_bg := normalize_blood_group(blood.value)):
        fields["blood_group"] = make_field(parsed_bg[0], blood.row, parsed_bg[1] * blood.certainty)

    for key, labels in _RISK_FACTORS.items():
        hit = find_labelled(rows, labels, stop_labels=[lbl for ls in _RISK_FACTORS.values() for lbl in ls])
        if not hit:
            continue
        answer = hit.value.strip().lower().split(" ")[0].strip(".,;")
        if answer in _YES:
            fields[key] = make_field("yes", hit.row, hit.certainty)
        elif answer in _NO:
            fields[key] = make_field("no", hit.row, hit.certainty)

    for row in rows:
        for result in parse_result_rows(row):
            if result["analyte"] == "hemoglobin" and "first_visit_labs.hemoglobin" not in fields:
                fields["first_visit_labs.hemoglobin"] = {k: result[k] for k in _FIELD_KEYS if k in result}
            elif result.get("glucose_context") and "first_visit_labs.blood_glucose" not in fields:
                fields["first_visit_labs.blood_glucose"] = {k: result[k] for k in _FIELD_KEYS if k in result}
                fields["first_visit_labs.glucose_context"] = make_field(result["glucose_context"], row, 1.0)
    return fields


_FIELD_KEYS = ("value", "confidence", "page", "box", "needs_attention", "source_text", "note")

PARSERS: dict[str, Callable[[list[OCRLine]], dict]] = {
    "id_document": parse_id_document,
    "pregnancy_record": parse_pregnancy_record,
    "lab_report": parse_lab_report,
}
