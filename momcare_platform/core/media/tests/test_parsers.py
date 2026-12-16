"""The field dictionaries, on OCR-shaped text (Phase 6).

Fixtures are written the way EasyOCR returns text: table cells as separate
segments on one row (``|``), labels printed above values (a CNIC), and the
errors the spike actually saw -- "CN|C", "mg dL" with the slash lost, "00B"
for "DOB" -- plus the usual O/0 and l/1 swaps.
"""

from datetime import date, timedelta

import pytest

from momcare_platform.core.media.ocr.engine import OCRLine, lines_from_text
from momcare_platform.core.media.ocr.parsers import (
    ANALYTES_BY_CODE,
    convert,
    group_rows,
    parse_date,
    parse_id_document,
    parse_lab_report,
    parse_pregnancy_record,
    unit_key,
)


def values(fields: dict) -> dict:
    return {k: v["value"] for k, v in fields.items() if isinstance(v, dict) and "value" in v}


def results(fields: dict) -> dict:
    return {r["analyte"]: (r["value"], r["unit"], r["original_unit"]) for r in fields["results"]}


# ── Rows ──────────────────────────────────────────────────────────────────────


def test_segments_on_one_line_become_one_row_left_to_right():
    lines = [
        OCRLine("g/dL", 0.9, 1, [300, 101, 360, 125]),
        OCRLine("Haemoglobin", 0.9, 1, [20, 100, 160, 124]),
        OCRLine("10.2", 0.9, 1, [200, 99, 250, 123]),
        OCRLine("Platelets", 0.9, 1, [20, 140, 140, 164]),
    ]
    rows = group_rows(lines)
    assert [r.text for r in rows] == ["Haemoglobin 10.2 g/dL", "Platelets"]
    assert rows[0].box == [20, 99, 360, 125]


# ── Dates ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected", "sure"),
    [
        ("12/04/1995", date(1995, 4, 12), 0.95),  # day first by convention
        ("25-11-2026", date(2026, 11, 25), 1.0),  # only day-first is possible
        ("12.04.1995", date(1995, 4, 12), 0.95),
        ("1995-04-12", date(1995, 4, 12), 1.0),
        ("12 Apr 1995", date(1995, 4, 12), 1.0),
        ("12th April, 1995", date(1995, 4, 12), 1.0),
        ("April 12, 1995", date(1995, 4, 12), 0.9),
        ("04/25/2026", date(2026, 4, 25), 0.6),  # month-first only: read, flagged
        ("12/04/95", date(1995, 4, 12), 0.665),  # two-digit year is a guess
        ("1O/O4/2O26", date(2026, 4, 10), 0.95),  # O read for 0
    ],
)
def test_dates_are_day_first(text, expected, sure):
    parsed = parse_date(text)
    assert parsed is not None
    assert parsed[0] == expected
    assert parsed[1] == pytest.approx(sure, abs=0.01)


def test_no_date_is_none():
    assert parse_date("Haemoglobin 10.2") is None
    assert parse_date("31/02/2026") is None


# ── Identity documents ────────────────────────────────────────────────────────

CNIC_FRONT = """
PAKISTAN | National Identity Card
ISLAMIC REPUBLIC OF PAKISTAN
Name
AYESHA KHAN
Father Name
IMRAN KHAN
Gender | Country of Stay
F | Pakistan
Identity Number | Date of Birth | Date of Expiry
35202-1234567-1 | 12.04.1995 | 01.06.2029
"""


def test_cnic_front_layout_labels_above_values():
    fields = parse_id_document(lines_from_text(CNIC_FRONT))
    assert values(fields) == {
        "first_name": "Ayesha",
        "last_name": "Khan",
        "date_of_birth": "1995-04-12",
        "national_id": "35202-1234567-1",
    }
    # The father's name is never taken for hers.
    assert "Imran" not in str(values(fields))


def test_labelled_lines_with_ocr_noise():
    text = """
City Diagnostic Lab
Name: Ayesha Khan
00B: 12/04/1995
CN|C: 35202 1234567 1
Address: House 12, Street 4,
F-7/2 Islamabad
Mobile: 0300 1234567
"""
    fields = parse_id_document(lines_from_text(text, confidence=0.8))
    v = values(fields)
    assert v["first_name"] == "Ayesha" and v["last_name"] == "Khan"
    assert v["national_id"] == "35202-1234567-1"
    assert v["address_line1"] == "House 12, Street 4, F-7/2 Islamabad"
    assert v["phone"] == "0300 1234567"
    # "00B" is not a label we know: no date of birth is invented from it.
    assert "date_of_birth" not in v
    # The address is always for a person to split into the form's lines.
    assert fields["address_line1"]["needs_attention"] is True


def test_thirteen_digits_without_dashes_are_formatted_and_flagged():
    fields = parse_id_document(lines_from_text("CNIC No 3520212345671\nName: Sana Ali", confidence=0.85))
    assert fields["national_id"]["value"] == "35202-1234567-1"
    assert fields["national_id"]["confidence"] < 0.75
    assert fields["national_id"]["needs_attention"] is True


def test_a_date_of_birth_in_the_future_needs_attention():
    fields = parse_id_document(lines_from_text("Name: Sana Ali\nDate of Birth: 12/04/2099"))
    assert fields["date_of_birth"]["value"] == "2099-04-12"
    assert fields["date_of_birth"]["needs_attention"] is True


def test_every_field_carries_page_box_and_source_text():
    fields = parse_id_document(lines_from_text("Name: Sana Ali"))
    first = fields["first_name"]
    assert set(first) >= {"value", "confidence", "page", "box", "needs_attention", "source_text"}
    assert first["page"] == 1 and len(first["box"]) == 4
    assert first["source_text"] == "Name: Sana Ali"


def test_an_unrelated_document_gives_no_fields():
    assert parse_id_document(lines_from_text("Thank you for shopping\nTotal 1,250")) == {}


# ── Previous pregnancy records ────────────────────────────────────────────────

ANC_CARD = """
CITY MATERNITY HOSPITAL | Antenatal Card
Name: Ayesha Khan | Age: 30
G3 P2+0 | Blood Group: O Rh +ve
LMP: 15/06/2026
EDD: 22/03/2027
Previous LSCS: Yes
Previous pre-eclampsia: No
Chronic Hypertension: Nil
Diabetes: no
Twins: No
Hb | 10.8 | g/dL
"""


def test_antenatal_card():
    fields = parse_pregnancy_record(lines_from_text(ANC_CARD))
    assert values(fields) == {
        "pregnancy.lmp": "2026-06-15",
        "pregnancy.edd": "2027-03-22",
        "pregnancy.gravida": 3,
        "pregnancy.para": 2,
        "blood_group": "O+",
        "pregnancy.previous_c_section": "yes",
        "pregnancy.previous_preeclampsia": "no",
        "pregnancy.chronic_hypertension": "no",
        "pregnancy.diabetes": "no",
        "pregnancy.multiple_pregnancy": "no",
        "first_visit_labs.hemoglobin": "10.8",
    }
    # The EDD's source is only set when the record says how it was dated.
    assert "pregnancy.edd_source" not in fields


def test_ultrasound_report_dates_the_edd_by_scan():
    text = """
OBSTETRIC ULTRASOUND REPORT
Patient: Sana Ali
Single live intrauterine pregnancy
Gestational age 11 weeks 2 days
EDD: 05 Jun 2027
"""
    fields = parse_pregnancy_record(lines_from_text(text))
    assert fields["pregnancy.edd"]["value"] == "2027-06-05"
    assert fields["pregnancy.edd_source"]["value"] == "ultrasound"
    # Inferred from the title, not stated on the EDD line: less certain.
    assert fields["pregnancy.edd_source"]["confidence"] < fields["pregnancy.edd"]["confidence"]


def test_edd_line_naming_its_method():
    usg = parse_pregnancy_record(lines_from_text("EDD (by USG): 24/03/2027"))
    assert usg["pregnancy.edd_source"]["value"] == "ultrasound"
    lmp = parse_pregnancy_record(lines_from_text("EDD by LMP: 24/03/2027"))
    assert lmp["pregnancy.edd_source"]["value"] == "lmp"


def test_gravida_and_para_written_out_and_primigravida():
    fields = parse_pregnancy_record(lines_from_text("Gravida: 2\nPara: 1"))
    assert (fields["pregnancy.gravida"]["value"], fields["pregnancy.para"]["value"]) == (2, 1)
    primi = parse_pregnancy_record(lines_from_text("Primigravida, 28 years"))
    assert (primi["pregnancy.gravida"]["value"], primi["pregnancy.para"]["value"]) == (1, 0)


def test_para_above_gravida_is_flagged():
    fields = parse_pregnancy_record(lines_from_text("G1 P3"))
    assert fields["pregnancy.para"]["needs_attention"] is True


@pytest.mark.parametrize(
    ("text", "group"),
    [
        ("Blood Group: B Positive", "B+"),
        ("Blood Group: AB -ve", "AB-"),
        ("Blood Group: 0+", "O+"),
        ("Blood group: A Rh negative", "A-"),
    ],
)
def test_blood_groups(text, group):
    assert parse_pregnancy_record(lines_from_text(text))["blood_group"]["value"] == group


def test_glucose_on_a_record_fills_the_first_visit_labs_with_its_timing():
    fields = parse_pregnancy_record(lines_from_text("FBS | 5.2 | mmol/L"))
    assert fields["first_visit_labs.blood_glucose"]["value"] == "93.68"
    assert fields["first_visit_labs.glucose_context"]["value"] == "fasting"


# ── Lab reports ───────────────────────────────────────────────────────────────

CBC_REPORT = """
CHUGHTAI LAB | Lahore
Patient Name: Ayesha Khan | Age/Sex: 30Y/F
Sample Collected: 20-Nov-2026 | Reported: 21-Nov-2026
Test | Result | Unit | Reference Range
Haemoglobin (Hb) | 9.8 | L | g/dL | 11.5 - 15.5
Total Leucocyte Count | 7.4 | x10^9/L | 4.0 - 11.0
Platelet Count | 2.5 | lac/cmm | 1.5 - 4.5
Serum Ferritin | 11 | ng/mL | 13 - 150
"""


def test_cbc_report_with_flags_and_lakh_units():
    fields = parse_lab_report(lines_from_text(CBC_REPORT))
    assert results(fields) == {
        "hemoglobin": ("9.8", "g/dL", "g/dL"),
        "wbc": ("7.4", "x10^3/µL", "x10^9/L"),
        "platelets": ("250", "x10^3/µL", "lac/cmm"),
        "ferritin": ("11", "ng/mL", "ng/mL"),
    }
    hb = fields["results"][0]
    assert (hb["reference_low"], hb["reference_high"], hb["reference_text"]) == ("11.5", "15.5", "11.5 - 15.5")
    platelets = next(r for r in fields["results"] if r["analyte"] == "platelets")
    assert (platelets["reference_low"], platelets["reference_high"]) == ("150", "450")
    assert fields["collected_on"]["value"] == "2026-11-20"
    assert fields["patient_name"]["value"] == "Ayesha Khan"


def test_si_units_are_converted_keeping_the_original():
    text = """
Sample collected on: 18/11/2026
Hemoglobin | 102 | g/L | 115 - 155
Fasting Blood Glucose | 5.6 | mmol/L | 3.9 - 5.5
HbA1c | 42 | mmol/mol
Creatinine | 62 | umol/L
"""
    fields = parse_lab_report(lines_from_text(text))
    by_code = {r["analyte"]: r for r in fields["results"]}
    hb = by_code["hemoglobin"]
    assert (hb["value"], hb["unit"], hb["original_value"], hb["original_unit"]) == ("10.2", "g/dL", "102", "g/L")
    assert (hb["reference_low"], hb["reference_high"]) == ("11.5", "15.5")
    glucose = by_code["fasting_glucose"]
    assert (glucose["value"], glucose["glucose_context"]) == ("100.89", "fasting")  # 5.6 x 18.016
    assert by_code["hba1c"]["value"] == "5.99"  # 0.09148 x 42 + 2.152
    assert by_code["creatinine"]["value"] == "0.7"  # 62 / 88.42


def test_spike_output_slash_lost_and_letter_digits():
    # EasyOCR's ['ur','en'] reading of the spike image, plus an O-for-0 slip.
    text = "Haemoglobin 1O.2 g dL\nBlood Glucose (F) 94 mgldL"
    assert results(parse_lab_report(lines_from_text(text, confidence=0.45))) == {
        "hemoglobin": ("10.2", "g/dL", "g dL"),
        "fasting_glucose": ("94", "mg/dL", "mg/dL"),  # the "/" EasyOCR read as "l", put back
    }


def test_random_and_unspecified_glucose_and_their_synonyms():
    text = "RBS 142 mg/dl\nBSF: 88 mg%\nBlood Sugar 120 mg/dL"
    fields = parse_lab_report(lines_from_text(text))
    assert {r["analyte"]: r.get("glucose_context") for r in fields["results"]} == {
        "random_glucose": "random",
        "fasting_glucose": "fasting",
        "glucose": "unknown",
    }


def test_hba1c_is_never_read_as_hemoglobin():
    fields = parse_lab_report(lines_from_text("HbA1c 5.4 %\nHb 11.2 g/dL"))
    assert results(fields) == {"hba1c": ("5.4", "%", "%"), "hemoglobin": ("11.2", "g/dL", "g/dL")}


@pytest.mark.parametrize(
    "row",
    [
        "Hemoglobin A1c 6.2 %",
        "Haemoglobin A1C | 6.2 | % | 4.0 - 5.6",
        "Hb A1c 6.2 %",
        "Hgb-A1C 6.2%",
        "Hemoglobin (A1c) 6.2 %",
        "\u2022 Hemoglobin A1c 6,2%",
        "Hemoglobin Alc 6.2 %",  # the 1 of "A1c" read as an l
    ],
)
def test_hemoglobin_a1c_is_the_sugar_test_not_a_haemoglobin_count(row):
    # Left alone these came out as haemoglobin 6.2 g/dL: a severe-anaemia reading
    # that was never measured, which would be scored and alerted on once verified.
    fields = parse_lab_report(lines_from_text(row))
    assert results(fields) == {"hba1c": ("6.2", "%", "%")}
    assert "hemoglobin" not in results(fields)


def test_a_plain_haemoglobin_beside_an_a1c_row_stays_a_haemoglobin():
    fields = parse_lab_report(lines_from_text("Hemoglobin | 10.2 | g/dL\nHemoglobin A1c | 6.2 | %"))
    assert results(fields) == {"hemoglobin": ("10.2", "g/dL", "g/dL"), "hba1c": ("6.2", "%", "%")}


HEALTH_SUMMARY = """
ANNUAL HEALTH SUMMARY
Patient Name John Doe
Date of Birth 03/15/1870
Review of Vitals and Lab Results
\u2022 Blood pressure 13035 mmHg
\u2022 Heart rate 79 bpm
\u2022 Body mass Index 27.5
\u2022 Cholesterel (mgd) 210 mg/dL
\u2022 Hemogiobin A1c 6,2%
Medical Issues Over the Year
\u2022 Hypertension
\u2022 Type 2 Diabetes
"""


def test_a_look_alike_letter_in_the_test_name_is_read_but_flagged():
    # A real submitted document spelled "Hemoglobin" with an i for the l, which is also
    # the commonest EasyOCR slip. Nothing was extracted; now the lab value is, marked for a
    # person to confirm, and the history around it is still ignored.
    fields = parse_lab_report(lines_from_text(HEALTH_SUMMARY, confidence=0.95))
    # The heart rate is read too since the vital signs were added (9 Dec); "13035 mmHg" is a
    # blood pressure whose slash was lost, so it is left unread rather than guessed.
    assert results(fields) == {"heart_rate": ("79", "bpm", "bpm"), "hba1c": ("6.2", "%", "%")}
    row = by_analyte(fields)["hba1c"]
    assert row["needs_attention"] is True
    assert row["confidence"] <= 0.5
    assert 'read as "Hemogiobin"' in row["note"]


def test_a_correctly_printed_name_is_not_flagged_for_its_spelling():
    fields = parse_lab_report(lines_from_text("Creatinine 0.8 mg/dL", confidence=0.95))
    row = fields["results"][0]
    assert row["needs_attention"] is False
    assert "read as" not in row.get("note", "")


def test_look_alike_letters_are_tolerated_only_in_long_test_names():
    loose = parse_lab_report(lines_from_text("Creatlnine 0.8 mg/dL", confidence=0.95))
    assert results(loose) == {"creatinine": ("0.8", "mg/dL", "mg/dL")}
    assert loose["results"][0]["needs_attention"] is True
    # "Pit" folds to "plt", but a short name is never matched loosely: it is a different word.
    assert parse_lab_report(lines_from_text("Pit 250 x10^3/uL"))["results"] == []
    assert parse_lab_report(lines_from_text("Hb1 10.2 g/dL"))["results"] == []


def test_a_missing_unit_is_assumed_and_flagged():
    fields = parse_lab_report(lines_from_text("Haemoglobin 10.4\nGlucose (R) 6.1"))
    by_code = {r["analyte"]: r for r in fields["results"]}
    assert by_code["hemoglobin"]["value"] == "10.4"
    assert by_code["hemoglobin"]["needs_attention"] is True
    # A glucose of 6.1 can only be mmol/L.
    assert by_code["random_glucose"]["value"] == "109.9"
    assert "mmol/L" in by_code["random_glucose"]["note"]


def test_an_implausible_value_is_flagged_not_dropped():
    fields = parse_lab_report(lines_from_text("Hemoglobin 102 g/dL"))
    hb = fields["results"][0]
    assert hb["value"] == "102" and hb["needs_attention"] is True


def test_a_wrong_unit_for_the_analyte_is_not_guessed():
    # "Hb 10.2 mg/dL" is a misprint or misread; a unit we cannot convert from
    # is left out, the value flagged, never silently converted.
    fields = parse_lab_report(lines_from_text("Hb 10.2 mmHg"))
    assert fields["results"][0]["original_unit"] == ""
    assert fields["results"][0]["needs_attention"] is True


def test_report_date_is_a_flagged_fallback_for_collection_date():
    fields = parse_lab_report(lines_from_text("Reported on: 21/11/2026\nHb 11 g/dL"))
    assert fields["collected_on"]["value"] == "2026-11-21"
    assert fields["collected_on"]["needs_attention"] is True


def test_a_collection_date_of_tomorrow_on_the_server_clock_is_not_in_the_future():
    # The server's day is UTC's: a report collected today in Pakistan and read before 5 AM
    # there carried tomorrow's date and was flagged "in the future" (11 Dec 2026).
    tomorrow = date.today() + timedelta(days=1)
    fields = parse_lab_report(lines_from_text(f"Sample Collected: {tomorrow:%d/%m/%Y}\nHb 11 g/dL"))
    assert fields["collected_on"]["value"] == tomorrow.isoformat()
    assert fields["collected_on"]["needs_attention"] is False


def test_a_collection_date_two_days_ahead_is_in_the_future():
    later = date.today() + timedelta(days=2)
    fields = parse_lab_report(lines_from_text(f"Sample Collected: {later:%d/%m/%Y}\nHb 11 g/dL"))
    assert fields["collected_on"]["needs_attention"] is True
    assert fields["collected_on"]["note"] == "in the future"


def test_each_analyte_once_first_row_wins():
    fields = parse_lab_report(lines_from_text("Hb 10.1 g/dL\nHaemoglobin 12.0 g/dL"))
    assert results(fields) == {"hemoglobin": ("10.1", "g/dL", "g/dL")}


def test_conversion_table_reaches_every_platform_unit():
    for analyte in ANALYTES_BY_CODE.values():
        converted = convert(analyte, __import__("decimal").Decimal("1"), analyte.unit)
        assert converted is not None, analyte.code
        assert converted[1] == 1.0


def test_a_missed_result_is_not_replaced_by_the_reference_range():
    # Real EasyOCR output: the lone "7" was not detected, leaving "13 - 150".
    fields = parse_lab_report(lines_from_text("Serum Ferritin | 13 - 150 | ng/mL\nHb 10.4 g/dL"))
    assert results(fields) == {"hemoglobin": ("10.4", "g/dL", "g/dL")}


def test_with_a_result_column_the_value_is_read_only_from_it():
    # The result cell was not detected: the row's only numbers are the range.
    text = (
        "Test | Result | Unit | Reference\nSerum Ferritin | | ng/mL | 13 150\nHaemoglobin | 10.4 | g/dL | 11.5 - 15.5"
    )
    assert results(parse_lab_report(lines_from_text(text))) == {"hemoglobin": ("10.4", "g/dL", "g/dL")}


def test_a_fathers_or_husbands_name_printed_first_is_never_taken_for_hers():
    text = "Husband Name: Bilal Ahmed\nFather Name: Imran Khan\nName: Ayesha Khan"
    fields = parse_id_document(lines_from_text(text))
    assert (fields["first_name"]["value"], fields["last_name"]["value"]) == ("Ayesha", "Khan")


# ── Vital signs on a report, and reports that print a column per moment ───────────────

HOSPITAL_SUMMARY = """
Vital Signs | Admission | Discharge
Heart Rate (beats/min) | 96 | 62
Respiratory Rate (breaths/min) | 36 | 18
Blood Pressure (mmHg) | 236/109 | 154/58
Lab values
White Blood Count (1,000/mm3) | 23.7 |
Hemoglobin (g/dl) | 14.6 | 8.5
BNP (mg/ml) | 562 |
BUN (mg/dl) | 22 | 62
Creatinine (mg/dl) | 1.5 | 1.2
Troponin (ng/ml) | 0.01 |
ECG
Heart Rate (beats/min) | 99 | 106
"""


def by_analyte(fields: dict) -> dict:
    return {r["analyte"]: r for r in fields["results"]}


def test_a_report_with_a_column_per_moment_gives_the_latest_value_and_names_the_other():
    fields = parse_lab_report(lines_from_text(HOSPITAL_SUMMARY, confidence=0.95))
    found = by_analyte(fields)
    assert {code: r["value"] for code, r in found.items()} == {
        "heart_rate": "62",
        "respiratory_rate": "18",
        "systolic_bp": "154",
        "diastolic_bp": "58",
        "wbc": "23.7",
        "hemoglobin": "8.5",
        "creatinine": "1.2",
    }
    assert found["hemoglobin"]["note"] == "Discharge column used; also printed: Admission 14.6"
    assert found["hemoglobin"]["unit"] == "g/dL" and found["hemoglobin"]["original_unit"] == "g/dl"
    # The unit came from the label's brackets, so nothing is flagged for a missing unit.
    assert found["hemoglobin"]["needs_attention"] is False
    # Blood pressure is one pair: both numbers carry the same note, in mmHg.
    assert found["systolic_bp"]["note"] == found["diastolic_bp"]["note"]
    assert "Admission 236/109" in found["systolic_bp"]["note"]
    assert (found["systolic_bp"]["unit"], found["diastolic_bp"]["unit"]) == ("mmHg", "mmHg")
    # The Discharge cell is empty for this row: the Admission value is used and says so.
    assert found["wbc"]["note"] == "only the Admission column has a value"
    # The ECG's own "Heart Rate" row further down does not replace the vital sign above it.
    assert found["heart_rate"]["source_text"].startswith("Heart Rate (beats/min) 96")


def test_without_a_moment_header_the_first_value_is_read_as_before():
    fields = parse_lab_report(lines_from_text("Heart Rate | 96 | 62\nHemoglobin | 14.6 | g/dL"))
    assert by_analyte(fields)["heart_rate"]["value"] == "96"
    assert "column" not in by_analyte(fields)["heart_rate"].get("note", "")


def test_the_later_moment_wins_whichever_side_it_is_printed_on():
    text = "Test | Current | Previous\nHemoglobin (g/dl) | 11.2 | 9.8"
    found = by_analyte(parse_lab_report(lines_from_text(text)))
    assert found["hemoglobin"]["value"] == "11.2"
    assert found["hemoglobin"]["note"] == "Current column used; also printed: Previous 9.8"


def test_two_values_read_as_one_cell_are_flagged_and_the_later_one_kept():
    text = "Vital Signs | Admission | Discharge\nHemoglobin (g/dl) | 14.6 8.5"
    row = by_analyte(parse_lab_report(lines_from_text(text, confidence=0.95)))["hemoglobin"]
    assert row["value"] == "8.5"
    assert row["needs_attention"] is True and "check which column is which" in row["note"]


@pytest.mark.parametrize(
    ("text", "systolic", "diastolic"),
    [
        ("Blood Pressure 120/80 mmHg", "120", "80"),
        ("BP: 118 / 76", "118", "76"),
        ("B.P 135/88 mm Hg", "135", "88"),
        ("Blood pressure (systolic/diastolic) | 142/94", "142", "94"),
    ],
)
def test_a_blood_pressure_pair_is_two_results_in_mmhg(text, systolic, diastolic):
    found = by_analyte(parse_lab_report(lines_from_text(text, confidence=0.95)))
    assert (found["systolic_bp"]["value"], found["diastolic_bp"]["value"]) == (systolic, diastolic)
    assert not found["systolic_bp"]["needs_attention"] and not found["diastolic_bp"]["needs_attention"]


@pytest.mark.parametrize(
    "text",
    [
        "Blood pressure 13035 mmHg",  # the slash was lost: never guessed
        "Blood Pressure 120",
        "BP",
        "Blood pressure 12/8/2026",
    ],
)
def test_a_blood_pressure_that_is_not_a_pair_is_not_read(text):
    assert parse_lab_report(lines_from_text(text))["results"] == []


def test_an_implausible_or_reversed_pair_is_read_but_flagged():
    for text in ("BP 320/110", "BP 80/120"):
        found = by_analyte(parse_lab_report(lines_from_text(text, confidence=0.95)))
        assert found["systolic_bp"]["needs_attention"] and found["diastolic_bp"]["needs_attention"], text
        assert "check the numbers" in found["systolic_bp"]["note"]


def test_separate_systolic_and_diastolic_rows_are_read():
    found = by_analyte(parse_lab_report(lines_from_text("Systolic BP | 128 | mmHg\nDiastolic BP | 82 | mmHg")))
    assert (found["systolic_bp"]["value"], found["diastolic_bp"]["value"]) == ("128", "82")


@pytest.mark.parametrize(
    ("text", "analyte", "value", "unit"),
    [
        ("Pulse 79 bpm", "heart_rate", "79", "bpm"),
        ("Heart Rate | 88 | beats/min | 60 - 100", "heart_rate", "88", "bpm"),
        ("Respiratory rate 18 /min", "respiratory_rate", "18", "/min"),
        ("SpO2 98 %", "spo2", "98", "%"),
        ("Oxygen saturation (%) | 97", "spo2", "97", "%"),
        ("Temperature 98.6 F", "temperature", "98.6", "°F"),
        ("Temp | 37.2 | °C", "temperature", "98.96", "°F"),
    ],
)
def test_the_other_vital_signs_are_read_in_the_platforms_units(text, analyte, value, unit):
    row = by_analyte(parse_lab_report(lines_from_text(text, confidence=0.95)))[analyte]
    assert (row["value"], row["unit"]) == (value, unit)


def test_a_temperature_with_no_unit_that_fits_celsius_is_converted_and_flagged():
    row = by_analyte(parse_lab_report(lines_from_text("Temperature 38.5", confidence=0.95)))["temperature"]
    assert row["value"] == "101.3" and row["needs_attention"] is True
    assert "assumed °C" in row["note"]


@pytest.mark.parametrize(
    "text",
    [
        "Pulse pressure 45 mmHg",
        "Heart rate variability 48 ms",
        "Pulse oximetry 98 %",
        "Pulse Ox 98 %",
        "RR interval 800 ms",
        "Heart rate (fetal) 140 bpm",
        "Fetal heart rate 140 bpm",
    ],
)
def test_a_label_that_only_starts_like_a_vital_is_not_one(text):
    assert parse_lab_report(lines_from_text(text))["results"] == []


def test_a_unit_in_the_label_is_read_and_a_count_in_it_is_never_her_number():
    found = by_analyte(parse_lab_report(lines_from_text("Platelet Count (x10^3/uL) | 250", confidence=0.95)))
    assert found["platelets"]["value"] == "250" and found["platelets"]["needs_attention"] is False
    # A bracket naming a unit the table does not know still does not become the value.
    other = by_analyte(parse_lab_report(lines_from_text("Creatinine (2 per dl) | 0.8", confidence=0.95)))
    assert other["creatinine"]["value"] == "0.8"


# ── Glucose timing printed after the name; ranges whose dash was lost (10 Dec 2026) ──


@pytest.mark.parametrize(
    ("row", "analyte"),
    [
        ("Blood Glucose (Random) 118 mg/dL", "random_glucose"),
        ("Blood Glucose Random 118 mg/dL", "random_glucose"),
        ("Blood Sugar - Random 118 mg/dl", "random_glucose"),
        ("Plasma Glucose (R) 118 mg/dL", "random_glucose"),
        ("Blood Glucose (Random 118 mg/dL", "random_glucose"),  # closing bracket not read
        ("Blood Glucose (Fasting) 92 mg/dL", "fasting_glucose"),
        ("Plasma Glucose [F] 92 mg/dL", "fasting_glucose"),
        ("Blood Glucose 118 mg/dL", "glucose"),
        ("Blood Glucose (2 hr PP) 140 mg/dL", "glucose"),  # a timing we do not file stays "not stated"
    ],
)
def test_the_glucose_timing_printed_after_the_name_is_kept(row, analyte):
    # Live 10 Dec: "Blood Glucose (Random)" was filed as timing not stated, because the
    # longest name at the start of the row is "blood glucose".
    found = parse_lab_report(lines_from_text(row))["results"]
    assert [(r["analyte"], r["value"]) for r in found] == [(analyte, row.split()[-2])]


def _boxed(rows: list[list[tuple[int, int, str]]]) -> list[OCRLine]:
    lines = []
    for number, row in enumerate(rows):
        top = 100.0 + number * 70
        lines += [OCRLine(text=t, confidence=0.99, box=[float(x0), top, float(x1), top + 36]) for x0, x1, t in row]
    return lines


_HEADER = [(89, 163, "Test"), (360, 467, "Result"), (513, 583, "Unit"), (644, 921, "Reference Range")]


def test_a_range_read_as_two_cells_under_the_range_header_is_read():
    # EasyOCR's own output for the live test page of 10 Dec 2026: two of the three ranges came
    # back as two cells with the dash lost, and neither was read.
    lines = _boxed(
        [
            _HEADER,
            [(86, 298, "Haemoglobin"), (435, 507, "10.6"), (571, 645, "gldL"), (710, 879, "11.5 - 15.5")],
            [
                (88, 480, "Blood Glucose (Random)"),
                (517, 579, "118"),
                (650, 757, "mgldL"),
                (809, 859, "70"),
                (877, 941, "140"),
            ],
            [
                (88, 311, "Platelet Count"),
                (417, 483, "245"),
                (555, 683, "X1OA9/L"),
                (721, 787, "150"),
                (805, 869, "400"),
            ],
        ]
    )
    found = {
        r["analyte"]: (r["value"], r["reference_low"], r["reference_high"]) for r in parse_lab_report(lines)["results"]
    }
    assert found == {
        "hemoglobin": ("10.6", "11.5", "15.5"),
        "random_glucose": ("118", "70", "140"),
        "platelets": ("245", "150", "400"),
    }


@pytest.mark.parametrize(
    ("header", "cells"),
    [
        ([h for h in _HEADER if h[2] != "Reference Range"], [(809, 859, "70"), (877, 941, "140")]),  # no range header
        (_HEADER, [(809, 859, "140"), (877, 941, "70")]),  # high before low
        (_HEADER, [(700, 750, "70"), (780, 830, "100"), (877, 941, "140")]),  # three numbers
        (_HEADER, [(809, 859, "70")]),  # one number
    ],
)
def test_two_loose_numbers_are_a_range_only_under_the_header_low_before_high(header, cells):
    lines = _boxed([header, [(88, 300, "Blood Sugar"), (517, 579, "118"), (650, 757, "mg/dL"), *cells]])
    (result,) = parse_lab_report(lines)["results"]
    assert result["value"] == "118"
    assert (result["reference_low"], result["reference_high"]) == (None, None)


@pytest.mark.parametrize(
    "printed", ["X1OA9/L", "x10A9/L", "X1O^9/L", "x1Oe9/L", "10A9/L", "X1OA3/µL", "10^9/L", "10^3/uL", "10⁹/L"]
)
def test_a_count_unit_with_its_exponent_misread_is_still_the_printed_unit(printed):
    # EasyOCR read "X10^9/L" as "X1OA9/L" on a synthetic CBC, and a unit printed without
    # its "x" ("10^9/L") was cut off as if it were the range: both rows used to fall back
    # to "unit not read; assumed", flagged, with the printed unit thrown away.
    fields = parse_lab_report(lines_from_text(f"Platelet Count 245 {printed} 150 - 400"))
    row = fields["results"][0]
    assert (row["analyte"], row["value"], row["original_unit"]) == ("platelets", "245", printed)
    assert "unit not read" not in (row.get("note") or "")


@pytest.mark.parametrize("printed", ["1OA9", "x1OA9/dL", "x1OA6/L", "mg1OA9/L"])
def test_only_a_whole_count_unit_is_read_through_lookalikes(printed):
    # Nothing that is not exactly 10^3 or 10^9 per L/uL becomes a count unit.
    assert unit_key(printed) not in ("x10^9/l", "10^9/l", "x10^3/ul", "10^3/ul")


def test_a_count_unit_without_its_x_still_leaves_the_range_readable():
    text = "Platelet Count 245 10^9/L 150 - 400\nWBC 7.4 10^9/L 4.0 - 11.0"
    fields = parse_lab_report(lines_from_text(text))
    rows = {r["analyte"]: r for r in fields["results"]}
    assert (rows["platelets"]["reference_low"], rows["platelets"]["reference_high"]) == ("150", "400")
    assert (rows["wbc"]["value"], rows["wbc"]["reference_low"], rows["wbc"]["reference_high"]) == ("7.4", "4", "11")


def test_units_whose_slash_ocr_read_as_a_letter_are_read_and_shown_as_printed():
    # EasyOCR on a synthetic report (10 Dec 2026) read every "/" as "l" or "I": each of these
    # rows fell back to "unit not read; assumed ...", flagged, and HbA1c ("HbAIc") was lost.
    text = "\n".join(
        [
            "Platelet Count 245 X1OAIIL 150 - 400",
            "Serum Ferritin 18 nglmL 15 - 150",
            "TSH 2.1 mlUIL 0.1 - 2.5",
            "Respiratory Rate 18 Imin 12 - 20",
            "HbAIc 5.4 % 4.0 - 5.6",
        ]
    )
    rows = {r["analyte"]: r for r in parse_lab_report(lines_from_text(text))["results"]}
    assert {code: (r["value"], r["original_unit"]) for code, r in rows.items()} == {
        "platelets": ("245", "X1OAIIL"),
        "ferritin": ("18", "ng/mL"),
        "tsh": ("2.1", "miU/L"),
        "respiratory_rate": ("18", "/min"),
        "hba1c": ("5.4", "%"),
    }
    assert not any("unit not read" in (r.get("note") or "") for r in rows.values())


@pytest.mark.parametrize(
    ("row", "analyte"),
    [
        ("Serum Ferritin 18 mlUIL 15 - 150", "ferritin"),  # a TSH unit is not a ferritin unit
        ("TSH 2.1 nglmL 0.1 - 2.5", "tsh"),  # nor the other way round
        ("Serum Ferritin 18 nglmLl 15 - 150", "ferritin"),  # one slash only, the rest as read
    ],
)
def test_a_letter_is_read_as_a_slash_only_into_a_unit_of_that_test(row, analyte):
    rows = parse_lab_report(lines_from_text(row))["results"]
    assert [r["analyte"] for r in rows] in ([], [analyte])
    for r in rows:
        assert "/" not in r["original_unit"]


@pytest.mark.parametrize(
    "row",
    [
        "Hemoglobin (HbA1c) | 6.2 | %",
        "Hemoglobin, A1c | 6.2 | %",
        "Haemoglobin, glycated | 6.2 | %",
        "Hemoglobin glycosylated | 6.2 | %",
    ],
)
def test_review_batch41_more_a1c_labels_are_never_a_haemoglobin_count(row):
    codes = set(results(parse_lab_report(lines_from_text(row))))
    assert "hemoglobin" not in codes
    assert "hba1c" in codes


def test_review_batch41_a_results_table_header_is_not_her_name():
    text = "City Lab\nPatient: Ayesha Khan\nTest Name | Result | Unit | Reference Range\nHaemoglobin | 9.4 | g/dL | 11.5 - 15.5"
    fields = parse_lab_report(lines_from_text(text))
    assert "patient_name" not in fields
    doctor = "Doctor Name: Dr Imran\nPatient Name: Ayesha Khan\nHaemoglobin | 9.4 | g/dL"
    assert parse_lab_report(lines_from_text(doctor))["patient_name"]["value"] == "Ayesha Khan"
