"""Display flags on a visit, computed on read (Phase 16, design C2).

Prompts for the clinician at the visit -- never an alert, never a risk input
(the clinician is at the visit; design X2). Named sources only; "not reviewed
by an obstetrician" applies to both lines. The sources were not re-opened in
this build environment (no network): the lines below are the master design's
and are listed for the source check of the obstetric review.

- ``fetal_heart_rate_outside_110_160``: FHR below 110 or above 160 bpm. FIGO
  consensus guidelines on intrapartum fetal monitoring: cardiotocography
  (Ayres-de-Campos D, Spong CY, Chandraharan E. Int J Gynaecol Obstet
  2015;131:13-24): normal baseline 110-160 bpm. That is a CTG baseline line,
  used here as a prompt to listen again, not as a diagnosis.
- ``proteinuria_with_raised_bp``: urine protein 1+ or more on the dipstick AND
  the visit's own reading at or above 140/90 mmHg. WHO recommendations for
  prevention and treatment of pre-eclampsia and eclampsia, 2011 (the
  definition: new hypertension with proteinuria); the dipstick line "1+ or
  more = positive screen, to be quantified" is NICE NG133 (2019), section 1.5.
  140/90 is the hypertension line the safety net already uses.
- No fundal-height flag: WHO ANC 2016 recommendation B.2.2 advises against
  replacing abdominal palpation with symphysis-fundal height alone.
"""

from __future__ import annotations

FHR_LOW, FHR_HIGH = 110, 160
BP_SYSTOLIC, BP_DIASTOLIC = 140, 90

SOURCES = {
    "fetal_heart_rate_outside_110_160": (
        "FIGO consensus guidelines on intrapartum fetal monitoring: cardiotocography. "
        "Int J Gynaecol Obstet 2015;131:13-24 (normal baseline 110-160 bpm)."
    ),
    "proteinuria_with_raised_bp": (
        "WHO recommendations for prevention and treatment of pre-eclampsia and eclampsia, 2011; "
        "NICE NG133 (2019) section 1.5 (dipstick 1+ or more is a positive screen to quantify)."
    ),
}


def visit_flags(visit, reading=None) -> list[dict]:
    flags: list[dict[str, str | None]] = []
    fhr = visit.fetal_heart_rate_bpm
    if fhr is not None and (fhr < FHR_LOW or fhr > FHR_HIGH):
        flags.append(
            {
                "code": "fetal_heart_rate_outside_110_160",
                "detail": f"Fetal heart rate {fhr} bpm is outside 110-160 bpm. Listen again and consider review.",
                "source": SOURCES["fetal_heart_rate_outside_110_160"],
            }
        )
    if visit.fetal_heart_not_heard:
        flags.append(
            {
                "code": "fetal_heart_not_heard",
                "detail": "The fetal heart was not heard at this visit.",
                "source": None,
            }
        )
    if visit.urine_protein in visit.DIPSTICK_POSITIVE and reading is not None:
        systolic, diastolic = reading.systolic_bp, reading.diastolic_bp
        if systolic is not None and diastolic is not None and (systolic >= BP_SYSTOLIC or diastolic >= BP_DIASTOLIC):
            flags.append(
                {
                    "code": "proteinuria_with_raised_bp",
                    "detail": (
                        f"Urine protein {visit.urine_protein} with blood pressure "
                        f"{int(systolic)}/{int(diastolic)} mmHg: assess for pre-eclampsia."
                    ),
                    "source": SOURCES["proteinuria_with_raised_bp"],
                }
            )
    flags.extend(postnatal_flags(visit))
    return flags


# Phase 18 (design C3): postnatal findings that need a clinician's action,
# shown as prompts on the visit (never an alert -- the clinician is at the
# visit). WHO PCPNC 3rd ed. (2015), section D (postpartum care) and sections
# J-K (newborn care), page codes to be confirmed in the source check.
_PNC_PROMPTS = {
    ("lochia", "foul_smelling"): "Foul-smelling lochia: assess for infection.",
    ("lochia", "heavy"): "Heavy lochia: assess the bleeding.",
    ("uterus", "soft_or_tender"): "Uterus soft or tender: assess for bleeding or infection.",
    ("perineum", "infected_or_breakdown"): "Perineum or wound infected or breaking down: assess and treat.",
    ("breasts", "red_tender"): "Red, tender breast: assess for mastitis.",
}


def postnatal_flags(visit) -> list[dict]:
    if visit.kind != "pnc":
        return []
    flags: list[dict[str, str | None]] = []
    for (field, value), detail in _PNC_PROMPTS.items():
        if getattr(visit, field) == value:
            flags.append({"code": f"{field}_{value}", "detail": detail, "source": "WHO PCPNC 3rd ed. (2015), D"})
    if visit.mood == "concern":
        flags.append(
            {
                "code": "mood_concern",
                "detail": "Mood concern noted: offer the EPDS or PHQ-9 screening.",
                "source": "WHO 2022 postnatal recommendations (screening for postnatal depression)",
            }
        )
    for check in visit.newborn_checks or []:
        if check.get("danger_signs_found"):
            flags.append(
                {
                    "code": "newborn_danger_sign",
                    "detail": f"Danger sign found in baby {check.get('order') or ''}: refer the baby now.".replace(
                        "  ", " "
                    ),
                    "source": "WHO PCPNC 3rd ed. (2015), J-K",
                }
            )
    return flags
