"""Daily nutrient requirements in pregnancy, and the sources they come from (Phase 14).

Pure data and pure functions -- no database. Every number here is copied from
a named source (``SOURCES``) and the design doc
(``docs/design/2026-12-01-phase-14-nutrition-design.md``) lists the table each
one comes from. **Not reviewed by an obstetrician or a dietitian**: required
before real clinical use, like every other threshold in this project.

What is scored, and why only this:

- **Reach** nutrients (more is better up to the target): protein, iron,
  calcium, fibre and carbohydrate. Their pregnancy DRIs do not change by
  trimester (the DRI summary tables give one pregnancy value), so the
  trimester changes nothing here except through calcium's age band.
- **Energy is not scored.** The pregnancy EER adds +0 / +340 / +452 kcal by
  trimester to an individual non-pregnant EER that needs her weight, height and
  activity, which the platform does not hold -- a fixed calorie number would be
  invented. Calorie targets are also never shown to her (the care plan's rule).
- **Sodium** is scored only when she has hypertension, as an upper limit, and
  only when the counted amount already proves she is over it (see ``scoring``).
- Supplements (WHO's 30-60 mg daily iron, folic acid) are medication, decided
  by her clinician, never part of a food score.
"""

from __future__ import annotations

from dataclasses import dataclass

# Conditions a clinician's data can give her (``conditions.py``).
ANAEMIA = "anaemia"
HYPERTENSION = "hypertension"
DIABETES = "diabetes"
CONDITIONS = (ANAEMIA, HYPERTENSION, DIABETES)

KIND_REACH = "reach"  # at least the target
KIND_LIMIT = "limit"  # at most the target

SOURCES: dict[str, str] = {
    "DRI_MACRO": (
        "Institute of Medicine (Food and Nutrition Board). Dietary Reference Intakes for Energy, Carbohydrate, "
        "Fiber, Fat, Fatty Acids, Cholesterol, Protein, and Amino Acids. National Academies Press, 2002/2005 -- "
        "DRI summary table 'Recommended Dietary Allowances and Adequate Intakes, Total Water and Macronutrients', "
        "Pregnancy rows (14-18, 19-30, 31-50 y): carbohydrate RDA 175 g/d, total fibre AI 28 g/d, protein RDA 71 g/d"
    ),
    "DRI_AMDR": (
        "Institute of Medicine, DRI Macronutrients report (2002/2005) -- summary table 'Acceptable Macronutrient "
        "Distribution Ranges': carbohydrate 45-65% of energy for adults (no separate pregnancy range)"
    ),
    "DRI_ELEMENTS": (
        "Institute of Medicine. DRIs for Vitamin A, Vitamin K, ... Iron, ... and Zinc (2001) and DRIs for Calcium "
        "and Vitamin D (2011) -- DRI summary table 'Recommended Dietary Allowances and Adequate Intakes, Elements', "
        "Pregnancy rows: iron RDA 27 mg/d (all ages); calcium RDA 1300 mg/d (14-18 y), 1000 mg/d (19-50 y)"
    ),
    "NASEM_SODIUM": (
        "National Academies of Sciences, Engineering, and Medicine. Dietary Reference Intakes for Sodium and "
        "Potassium. National Academies Press, 2019 -- Summary table of sodium DRIs, 'Chronic Disease Risk "
        "Reduction Intake (CDRR)': reduce intakes above 2300 mg/d, pregnancy 14-50 y"
    ),
    "ADA_SOC15": (
        "American Diabetes Association Professional Practice Committee. 15. Management of Diabetes in Pregnancy: "
        "Standards of Care in Diabetes -- 2025. Diabetes Care 2025;48(Suppl. 1), nutrition subsection: the "
        "DRI for all pregnant individuals is a minimum of 175 g carbohydrate, 71 g protein and 28 g fibre"
    ),
    "WHO_HB_2024": (
        "WHO. Guideline on haemoglobin cutoffs to define anaemia in individuals and populations. Geneva, 2024 -- "
        "Table 3 (pregnancy: < 110 g/L in the first and third trimesters, < 105 g/L in the second); imported "
        "from momcare_model.safety_net, never retyped"
    ),
    "NICE_NG133": (
        "NICE NG133, Hypertension in pregnancy (2019), section 1.1 (reducing the risk of hypertensive disorders): do not recommend salt restriction "
        "during pregnancy solely to prevent gestational hypertension or pre-eclampsia -- why the sodium line here "
        "is the general CDRR, not a stricter restriction"
    ),
}

# Product decisions (NOT from a source): how much a condition's nutrient
# weighs in the score. Recorded as builder's calls; awaiting clinical review.
BASE_WEIGHT = 1
CONDITION_WEIGHT = 2

PROTEIN_G = 71.0
CARBOHYDRATE_G = 175.0
FIBRE_G = 28.0
IRON_MG = 27.0
CALCIUM_MG_ADULT = 1000.0
CALCIUM_MG_ADOLESCENT = 1300.0
ADOLESCENT_MAX_AGE = 18  # the DRI's 14-18 y pregnancy row
SODIUM_LIMIT_MG = 2300.0
CARB_AMDR_MAX_PERCENT = 65.0
# Atwater general factor for carbohydrate (4 kcal/g), used only to express
# carbohydrate as a share of energy against the AMDR.
KCAL_PER_G_CARBOHYDRATE = 4.0


@dataclass(frozen=True)
class Requirement:
    nutrient: str  # a MealEntry nutrient field
    label: str
    unit: str
    kind: str
    target: float
    weight: int
    sources: tuple[str, ...]
    why: str = ""

    def as_dict(self) -> dict:
        return {
            "nutrient": self.nutrient,
            "label": self.label,
            "unit": self.unit,
            "kind": self.kind,
            "target": self.target,
            "weight": self.weight,
            "sources": list(self.sources),
            "why": self.why,
        }


def requirements_for(*, age: int | None, conditions: tuple[str, ...] | frozenset[str]) -> list[Requirement]:
    """Her scored requirements. ``age`` None = unknown: the adult calcium line
    (the lower one), never a guess that she is an adolescent."""
    conditions = frozenset(conditions)
    adolescent = age is not None and age <= ADOLESCENT_MAX_AGE
    reqs = [
        Requirement("protein_g", "Protein", "g", KIND_REACH, PROTEIN_G, BASE_WEIGHT, ("DRI_MACRO", "ADA_SOC15")),
        Requirement(
            "iron_mg",
            "Iron",
            "mg",
            KIND_REACH,
            IRON_MG,
            CONDITION_WEIGHT if ANAEMIA in conditions else BASE_WEIGHT,
            ("DRI_ELEMENTS",),
            "Counts double: her haemoglobin is below the anaemia line." if ANAEMIA in conditions else "",
        ),
        Requirement(
            "calcium_mg",
            "Calcium",
            "mg",
            KIND_REACH,
            CALCIUM_MG_ADOLESCENT if adolescent else CALCIUM_MG_ADULT,
            BASE_WEIGHT,
            ("DRI_ELEMENTS",),
        ),
        Requirement("fibre_g", "Fibre", "g", KIND_REACH, FIBRE_G, BASE_WEIGHT, ("DRI_MACRO", "ADA_SOC15")),
        Requirement(
            "carbohydrate_g",
            "Carbohydrate",
            "g",
            KIND_REACH,
            CARBOHYDRATE_G,
            CONDITION_WEIGHT if DIABETES in conditions else BASE_WEIGHT,
            ("DRI_MACRO", "ADA_SOC15", "DRI_AMDR") if DIABETES in conditions else ("DRI_MACRO",),
            (
                "Counts double with diabetes: the 175 g minimum, and no points when carbohydrate is above "
                f"{CARB_AMDR_MAX_PERCENT:.0f}% of the energy counted."
            )
            if DIABETES in conditions
            else "",
        ),
    ]
    if HYPERTENSION in conditions:
        reqs.append(
            Requirement(
                "sodium_mg",
                "Sodium",
                "mg",
                KIND_LIMIT,
                SODIUM_LIMIT_MG,
                CONDITION_WEIGHT,
                ("NASEM_SODIUM", "NICE_NG133"),
                "An upper limit with high blood pressure. Salt added while cooking or at the table is not in any "
                "food table, so this only ever shows that she is over the limit -- never that she is under it.",
            )
        )
    return reqs


def reference_payload() -> dict:
    """``GET /api/meta/nutrition-requirements/``: the whole table and its sources."""
    return {
        "reviewed_by_clinician": False,
        "note": "Not reviewed by an obstetrician or a dietitian. Required before real clinical use.",
        "base": [r.as_dict() for r in requirements_for(age=None, conditions=())],
        "adolescent_calcium_mg": CALCIUM_MG_ADOLESCENT,
        "adolescent_max_age": ADOLESCENT_MAX_AGE,
        "conditions": {
            ANAEMIA: "Iron counts double. From her latest measured haemoglobin below the WHO line for her trimester.",
            HYPERTENSION: (
                f"Sodium becomes an upper limit of {SODIUM_LIMIT_MG:.0f} mg (weight {CONDITION_WEIGHT}). From "
                "chronic hypertension recorded on her pregnancy, or her latest blood pressure at or above 140/90."
            ),
            DIABETES: (
                f"Carbohydrate counts double and earns nothing above {CARB_AMDR_MAX_PERCENT:.0f}% of energy. From "
                "diabetes recorded on her pregnancy by her clinician."
            ),
        },
        "not_scored": {
            "energy": "Needs her weight, height and activity (individual EER); calorie targets are never shown to her.",
            "supplements": "Iron and folic acid tablets are medication, decided by her clinician.",
        },
        "weights_note": "Weights (1, and 2 for a condition's nutrient) are a product decision awaiting review.",
        "sources": SOURCES,
    }
