"""Codes for the birth record, the newborn and the postnatal visit (Phase 18, design C3).

Every list here is a record-keeping vocabulary, not a clinical rule: nothing is
scored, alerted or prescribed from it. Sources are named where a list follows
one; the wording is our own (WHO text is CC BY-NC-SA 3.0 IGO, design X15). The
sources could not be re-opened from the build environment (no network): they
are listed for the obstetric review's source check. **Not reviewed by an
obstetrician or a paediatrician.**
"""

from __future__ import annotations

# ── Birth record ─────────────────────────────────────────────────────────────

PLACE_CHOICES = [
    ("this_facility", "This hospital"),
    ("other_facility", "Another facility"),
    ("home", "Home"),
    ("in_transit", "On the way to a facility"),
]

MODE_CHOICES = [
    ("spontaneous_vaginal", "Spontaneous vaginal birth"),
    ("assisted_vaginal", "Assisted vaginal birth (vacuum or forceps)"),
    ("caesarean_elective", "Caesarean section, planned"),
    ("caesarean_emergency", "Caesarean section, emergency"),
]
CAESAREAN_MODES = ("caesarean_elective", "caesarean_emergency")

# Who attended the birth. Doctor, nurse and midwife are the skilled birth
# attendants of SDG indicator 3.1.2; a lady health visitor is Pakistan's
# community midwifery cadre (listed separately so the indicator is never
# guessed).
ATTENDED_BY_CHOICES = [
    ("doctor", "Doctor"),
    ("midwife", "Midwife"),
    ("nurse", "Nurse"),
    ("lady_health_visitor", "Lady health visitor"),
    ("traditional_birth_attendant", "Traditional birth attendant"),
    ("relative_or_none", "A relative, or nobody"),
    ("unknown", "Not known"),
]

# Complications the clinician records (design C3). PPH is the clinician's
# diagnosis; the record also shows, as a display flag only, when the
# estimated blood loss is 500 ml or more (WHO recommendations for the
# prevention and treatment of postpartum haemorrhage, 2012: PPH is a blood
# loss of 500 ml or more within 24 hours after birth).
COMPLICATION_CHOICES = [
    ("pph", "Postpartum haemorrhage"),
    ("eclampsia", "Eclampsia"),
    ("obstructed_labour", "Obstructed labour"),
    ("perineal_tear_3_4", "Third- or fourth-degree perineal tear"),
    ("retained_placenta", "Retained placenta"),
    ("sepsis", "Sepsis"),
    ("other", "Other (described)"),
]
COMPLICATION_CODES = tuple(code for code, _ in COMPLICATION_CHOICES)
PPH_BLOOD_LOSS_ML = 500

# ── Newborn ──────────────────────────────────────────────────────────────────

OUTCOME_LIVE_BIRTH = "live_birth"
OUTCOME_FRESH_STILLBIRTH = "fresh_stillbirth"
OUTCOME_MACERATED_STILLBIRTH = "macerated_stillbirth"
OUTCOME_EARLY_NEONATAL_DEATH = "early_neonatal_death"
OUTCOME_CHOICES = [
    (OUTCOME_LIVE_BIRTH, "Live birth"),
    (OUTCOME_FRESH_STILLBIRTH, "Fresh stillbirth"),
    (OUTCOME_MACERATED_STILLBIRTH, "Macerated stillbirth"),
    # Born alive, died within the first 7 days (WHO definition).
    (OUTCOME_EARLY_NEONATAL_DEATH, "Early neonatal death"),
]
STILLBIRTH_OUTCOMES = (OUTCOME_FRESH_STILLBIRTH, OUTCOME_MACERATED_STILLBIRTH)
BORN_ALIVE_OUTCOMES = (OUTCOME_LIVE_BIRTH, OUTCOME_EARLY_NEONATAL_DEATH)

SEX_CHOICES = [("female", "Female"), ("male", "Male"), ("indeterminate", "Indeterminate")]

YES, NO, UNKNOWN = "yes", "no", "unknown"
TRI_STATE = [(YES, "Yes"), (NO, "No"), (UNKNOWN, "Not known")]

# Birth doses (yes/no per item): Pakistan's EPI gives BCG, OPV-0 and the
# hepatitis B birth dose at birth (WHO position papers on BCG 2018, polio
# 2022 and hepatitis B 2017 recommend the same for endemic settings); vitamin
# K 1 mg IM at birth is WHO's recommendation for every newborn (WHO
# recommendations on newborn health, 2017). The national schedule document is
# to be confirmed in the source check.
BIRTH_DOSES = {
    "bcg": "BCG",
    "opv0": "Oral polio vaccine, birth dose (OPV-0)",
    "hepb_birth": "Hepatitis B, birth dose",
    "vitamin_k": "Vitamin K",
}
DOSE_ANSWERS = ("given", "not_given", "unknown")

MAX_NEWBORNS = 6

# ── Postnatal visit (ClinicalVisit kind=pnc) ─────────────────────────────────
# What a postnatal contact records about her and each baby (WHO
# recommendations on maternal and newborn care for a positive postnatal
# experience, 2022: the content of each contact; WHO PCPNC 3rd ed. 2015,
# section D "postpartum care" and section J/K "newborn care"). Blank = not
# examined, never read as normal.

UTERUS_CHOICES = [("well_contracted", "Well contracted"), ("soft_or_tender", "Soft or tender")]
LOCHIA_CHOICES = [("normal", "Normal"), ("heavy", "Heavy"), ("foul_smelling", "Foul-smelling")]
PERINEUM_CHOICES = [
    ("healing", "Healing well"),
    ("painful", "Painful"),
    ("infected_or_breakdown", "Infected or breaking down"),
    ("not_applicable", "No tear, cut or wound"),
]
BREAST_CHOICES = [
    ("normal", "Normal"),
    ("engorged", "Engorged"),
    ("sore_nipples", "Sore or cracked nipples"),
    ("red_tender", "Red and tender (possible mastitis)"),
]
FEEDING_CHOICES = [
    ("exclusive_breastfeeding", "Breastfeeding only"),
    ("mixed", "Breast milk and other feeds"),
    ("not_breastfeeding", "Not breastfeeding"),
]
# Mood at the contact links to the screening (design C4): "concern" is the
# clinician's prompt to offer the EPDS/PHQ-9, never a diagnosis.
MOOD_CHOICES = [("no_concern", "No concern"), ("concern", "Concern: screening offered"), ("not_asked", "Not asked")]

# Family-planning counselling (record only, never a prescription): the
# methods of the WHO Family Planning global handbook (2018) and the WHO
# medical eligibility criteria for contraceptive use, 5th ed. (2015). The
# method she chose is what she said; MomCare does not judge eligibility.
FP_METHOD_CHOICES = [
    ("lam", "Lactational amenorrhoea method (LAM)"),
    ("progestin_only_pill", "Progestin-only pill"),
    ("implant", "Implant"),
    ("injectable", "Progestin-only injectable"),
    ("copper_iud", "Copper IUD"),
    ("lng_iud", "Levonorgestrel IUD"),
    ("combined_hormonal", "Combined hormonal method"),
    ("condoms", "Condoms"),
    ("female_sterilisation", "Female sterilisation"),
    ("partner_vasectomy", "Partner's vasectomy"),
    ("fertility_awareness", "Fertility awareness method"),
    ("undecided", "Undecided"),
    ("declined", "Declined family planning"),
]

NEWBORN_FEEDING_CHOICES = ("well", "poorly", "not_feeding", "not_assessed")
NEWBORN_CORD_CHOICES = ("clean_dry", "red_or_discharge", "not_checked")
NEWBORN_JAUNDICE_CHOICES = ("none", "present", "not_checked")

SOURCES = {
    "WHO-PNC22": "WHO recommendations on maternal and newborn care for a positive postnatal experience. Geneva: "
    "WHO, 2022 (at least four postnatal contacts: within 24 hours, 48-72 hours, 7-14 days and during week 6). "
    "Licence CC BY-NC-SA 3.0 IGO: cited, our own wording.",
    "WHO-PCPNC": "WHO. Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for essential practice, 3rd ed. "
    "Geneva: WHO, 2015 (section D postpartum care, sections J-K newborn care; page codes to be confirmed in the "
    "source check). Licence CC BY-NC-SA 3.0 IGO: cited, our own wording.",
    "WHO-PPH12": "WHO recommendations for the prevention and treatment of postpartum haemorrhage. Geneva: WHO, "
    "2012 (PPH: blood loss of 500 ml or more within 24 hours after birth).",
    "WHO-LBW": "WHO: low birth weight is a weight at birth under 2500 g (ICD-10 P07); preterm birth is before 37 "
    "completed weeks.",
    "WHO-NB17": "WHO recommendations on newborn health. Geneva: WHO, 2017 (vitamin K 1 mg IM at birth).",
    "WHO-MEC15": "WHO. Medical eligibility criteria for contraceptive use, 5th ed. Geneva: WHO, 2015; and the WHO/"
    "JHU Family Planning: a global handbook for providers, 2018 (the method list).",
    "PK-EPI": "Federal Expanded Programme on Immunization (EPI), Pakistan: BCG, OPV-0 and hepatitis B at birth "
    "(the national schedule document to be confirmed in the source check).",
}
