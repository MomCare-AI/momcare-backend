"""The clinical reminders (Phase 17, design C5): what is due when, and why.

A reminder **never prescribes, never orders and never closes itself**: it is
derived on read from her dates and obstetric history (design X9), and only a
clinician's recorded action (``ClinicalReminderAction``) changes its state.
Recording "aspirin started" or "IFA counselled" creates no medicine: a
prescription is the provider's, through the care plan's own provider-only path.

Windows are in days of gestation (``GA``), from the EDD (one home,
``core/common/obstetrics.py``). Sources are named per reminder below; the
wording is our own (WHO text is CC BY-NC-SA 3.0 IGO, design X15; the other
sources are cited facts). The sources could not be re-opened from the build
environment (no network): they are listed for the obstetric review's source
check. **Not reviewed by an obstetrician.**
"""

from __future__ import annotations

from dataclasses import dataclass

from momcare_platform.core.patients.models import Pregnancy

# ── States ───────────────────────────────────────────────────────────────────
NOT_YET = "not_yet"
DUE = "due"
OVERDUE = "overdue"  # window passed, still worth doing (GDM screen)
MISSED = "missed"  # window passed, no longer per the source (aspirin start)
DEFERRED = "deferred"
DONE = "done"
NEXT_DOSE_SCHEDULED = "next_dose_scheduled"
NOT_INDICATED = "not_indicated"
DECLINED = "declined"
NOT_APPLICABLE = "not_applicable"
UNKNOWN = "unknown"
STATES = (
    NOT_YET,
    DUE,
    OVERDUE,
    MISSED,
    DEFERRED,
    DONE,
    NEXT_DOSE_SCHEDULED,
    NOT_INDICATED,
    DECLINED,
    NOT_APPLICABLE,
    UNKNOWN,
)

# ── What a clinician records ─────────────────────────────────────────────────
ACTION_DONE = "done"
ACTION_NOT_INDICATED = "not_indicated"
ACTION_DECLINED = "declined"
ACTION_DEFERRED = "deferred"
ACTION_CHOICES = [
    (ACTION_DONE, "Done"),
    (ACTION_NOT_INDICATED, "Not indicated"),
    (ACTION_DECLINED, "Declined by her"),
    (ACTION_DEFERRED, "Deferred"),
]

GDM_SCREEN = "gdm_screen"
ASPIRIN_REVIEW = "aspirin_review"
TD_VACCINATION = "td_vaccination"
IFA_COUNSELLING = "ifa_counselling"
# Phase 18 (design C5's deferred rows): depression screening once in
# pregnancy and once after the birth, and the derived postnatal-contact row.
EPDS_SCREEN = "epds_screen"
PNC_CONTACT_DUE = "pnc_contact_due"

# Which part of the episode a reminder belongs to (Phase 18, design X1): an
# antenatal reminder becomes not applicable at the recorded birth (unless a
# recorded action already closed it); "both" runs once in each phase.
PHASE_ANTENATAL = "antenatal"
PHASE_BOTH = "both"
# The postnatal depression screen is due from this postnatal day (builder's
# call, labelled ours): the "baby blues" of the first days usually pass within
# two weeks, and the EPDS was validated at about six weeks after the birth
# (Cox 1987). Before it the postnatal screen is "not yet".
POSTNATAL_SCREEN_FROM_DAY = 14

SOURCES = {
    "WHO-ANC16": "WHO recommendations on antenatal care for a positive pregnancy experience. Geneva: WHO, 2016 "
    "(ISBN 978-92-4-154991-2). Licence CC BY-NC-SA 3.0 IGO: cited, our own wording.",
    "ADA-25": "American Diabetes Association Professional Practice Committee. 2. Diagnosis and Classification of "
    "Diabetes: Standards of Care in Diabetes -- 2025. Diabetes Care 2025;48(Suppl 1), section 2 (screen for "
    "gestational diabetes at 24-28 weeks in those not previously found to have diabetes). Facts with citation.",
    "WHO-GDM13": "WHO. Diagnostic criteria and classification of hyperglycaemia first detected in pregnancy. "
    "Geneva: WHO, 2013 (WHO/NMH/MND/13.2): 75 g OGTT -- fasting 5.1-6.9 mmol/L (92-125 mg/dL), 1 hour >= 10.0 "
    "mmol/L (180 mg/dL), 2 hours 8.5-11.0 mmol/L (153-199 mg/dL). Shown for reference only; MomCare never "
    "classifies a value.",
    "WHO-PE21": "WHO recommendation on antiplatelet agents for the prevention of pre-eclampsia. Geneva: WHO, 2021 "
    "(updating WHO 2011): low-dose aspirin for women at high risk, started before 20 weeks. Licence CC BY-NC-SA "
    "3.0 IGO: cited, our own wording.",
    "WHO-PE11": "WHO recommendations for prevention and treatment of pre-eclampsia and eclampsia. Geneva: WHO, "
    "2011 (high risk: previous pre-eclampsia, diabetes, chronic hypertension, renal disease, autoimmune disease, "
    "multiple pregnancy).",
    "USPSTF-21": "US Preventive Services Task Force. Aspirin use to prevent preeclampsia and related morbidity "
    "and mortality: recommendation statement. JAMA 2021;326(12):1186-1191 (high-risk factors as WHO 2011; "
    "low-dose aspirin after 12 weeks). Facts with citation.",
    "NICE-NG133": "NICE guideline NG133, Hypertension in pregnancy: diagnosis and management (2019), "
    "recommendation 1.1.2 (high-risk factors for pre-eclampsia). Facts with citation.",
    "WHO-TT17": "Tetanus vaccines: WHO position paper -- February 2017. Wkly Epidemiol Rec 2017;92(6):53-76 "
    "(the dose schedule for women of reproductive age by vaccination history).",
    "PK-EPI": "Federal Expanded Programme on Immunization (EPI), Pakistan: tetanus-diphtheria (Td) doses for "
    "women of child-bearing age (the national schedule document to be confirmed in the source check).",
    "WHO-PNC22": "WHO recommendations on maternal and newborn care for a positive postnatal experience. Geneva: "
    "WHO, 2022 (screening for postnatal depression and anxiety with a validated instrument; at least four "
    "postnatal contacts). Licence CC BY-NC-SA 3.0 IGO: cited, our own wording.",
    "ACOG-CO757": "ACOG Committee Opinion No. 757, Screening for Perinatal Depression. Obstet Gynecol "
    "2018;132:e208-12 (screen at least once in the perinatal period with a standardised, validated tool). Facts "
    "with citation.",
    "ACOG-CPG4": "ACOG Clinical Practice Guideline No. 4, Screening and Diagnosis of Mental Health Conditions "
    "During Pregnancy and Postpartum. Obstet Gynecol 2023;141:1232-61 (screen at the initial prenatal visit, "
    "later in pregnancy and after the birth). Facts with citation.",
    "EPDS-87": "Cox JL, Holden JM, Sagovsky R. Br J Psychiatry 1987;150:782-786 (validated around six weeks after "
    "the birth).",
}

# The six answers WHO 2011 / USPSTF 2021 call high risk for pre-eclampsia.
# (NICE NG133 lists multiple pregnancy as a moderate factor; WHO and USPSTF
# list it as high, and that is what this list follows.)
ASPIRIN_HIGH_RISK_FIELDS = (
    "previous_preeclampsia",
    "chronic_hypertension",
    "diabetes",
    "chronic_kidney_disease",
    "autoimmune_disease",
    "multiple_pregnancy",
)
FACTOR_LABELS = {
    "previous_preeclampsia": "Pre-eclampsia in an earlier pregnancy",
    "chronic_hypertension": "Chronic hypertension",
    "diabetes": "Diabetes (type 1 or 2) before pregnancy",
    "chronic_kidney_disease": "Chronic kidney disease",
    "autoimmune_disease": "Autoimmune disease (e.g. lupus, antiphospholipid syndrome)",
    "multiple_pregnancy": "Multiple pregnancy",
}
# Lab results a clinician may attach as GDM-screen evidence.
GLUCOSE_ANALYTES = ("fasting_glucose", "random_glucose", "glucose")
MAX_DOSE_NUMBER = 5  # the TT/Td series has at most five doses (WHO-TT17)


@dataclass(frozen=True)
class ReminderSpec:
    code: str
    label: str
    purpose: str
    care_activity: str
    # Window in GA days (inclusive); None = from booking / open-ended.
    window_from_days: int | None
    window_until_days: int | None
    # What an un-actioned reminder becomes after its window: OVERDUE or MISSED.
    after_window: str | None
    # Which states the care activity (and its dashboard count) lists.
    care_activity_states: tuple[str, ...]
    sources: tuple[str, ...]
    never_does: str
    allows_dose: bool = False
    allows_lab_result: bool = False
    # Phase 18: antenatal (closed by the birth) or both (once in each phase).
    phase: str = PHASE_ANTENATAL


REMINDERS: tuple[ReminderSpec, ...] = (
    ReminderSpec(
        GDM_SCREEN,
        "Gestational diabetes screen (24-28 weeks)",
        "Screen for gestational diabetes between 24+0 and 28+6 weeks, unless diabetes before pregnancy is "
        "recorded. Her latest glucose values are shown as possible evidence; only a clinician marks it done.",
        "gdm_screen_due",
        24 * 7,
        28 * 7 + 6,
        OVERDUE,
        (DUE, OVERDUE),
        ("ADA-25", "WHO-GDM13", "WHO-ANC16"),
        "Never orders a test and never marks itself done from a glucose value.",
        allows_lab_result=True,
    ),
    ReminderSpec(
        ASPIRIN_REVIEW,
        "Low-dose aspirin eligibility review (12-19 weeks)",
        "Review pre-eclampsia risk between 12+0 and 19+6 weeks (WHO: start before 20 weeks). Due when a "
        "high-risk factor is recorded or not yet answered; not applicable when all six are answered no.",
        "aspirin_review_due",
        12 * 7,
        19 * 7 + 6,
        MISSED,
        (DUE,),
        ("WHO-PE21", "WHO-PE11", "USPSTF-21", "NICE-NG133"),
        "Never prescribes: recording a decision creates no medicine; the provider adds any prescription to the "
        "care plan.",
    ),
    ReminderSpec(
        TD_VACCINATION,
        "Tetanus (TT/Td) vaccination",
        "From booking until a dose series is recorded complete or not needed. Each dose is recorded with its "
        "number; the date of the next dose is the clinician's, entered with the dose.",
        "td_due",
        None,
        None,
        None,
        (DUE,),
        ("WHO-ANC16", "WHO-TT17", "PK-EPI"),
        "Never schedules or gives a dose on its own; the next dose date is only what the clinician entered.",
        allows_dose=True,
    ),
    ReminderSpec(
        IFA_COUNSELLING,
        "Iron and folic acid counselling",
        "From booking until a clinician records that daily iron and folic acid were discussed (WHO ANC 2016 A.2.1).",
        "ifa_review_due",
        None,
        None,
        None,
        (DUE,),
        ("WHO-ANC16",),
        "Never prescribes: a supplement is added to the care plan by the provider.",
    ),
    ReminderSpec(
        EPDS_SCREEN,
        "Depression screening (EPDS or PHQ-9), once in pregnancy and once after the birth",
        "Offer a validated depression screen once during pregnancy (from booking) and once after the birth (from "
        "postnatal day 14). A screening recorded in that phase -- by a clinician or by her in the app -- marks it "
        "done; a clinician may also record it as done elsewhere, not indicated, declined or deferred.",
        "epds_screen_due",
        None,
        None,
        None,
        (DUE,),
        ("WHO-PNC22", "ACOG-CO757", "ACOG-CPG4", "EPDS-87"),
        "Never diagnoses: the screening's answers are read by a clinician; a positive screen goes to the "
        "mental-health follow-up care activity.",
        phase=PHASE_BOTH,
    ),
)
BY_CODE = {spec.code: spec for spec in REMINDERS}
CODE_CHOICES = [(spec.code, spec.label) for spec in REMINDERS]
CARE_ACTIVITIES = {spec.care_activity: spec.code for spec in REMINDERS}


def high_risk_answers(pregnancy) -> dict[str, list[str]]:
    present = [f for f in ASPIRIN_HIGH_RISK_FIELDS if getattr(pregnancy, f) == Pregnancy.YES]
    unanswered = [f for f in ASPIRIN_HIGH_RISK_FIELDS if getattr(pregnancy, f) == Pregnancy.UNKNOWN]
    return {"present": present, "unanswered": unanswered}


def not_applicable_reason(spec: ReminderSpec, pregnancy) -> str | None:
    """Why this reminder does not apply to her at all (None = it applies)."""
    if spec.code == GDM_SCREEN and pregnancy.diabetes == Pregnancy.YES:
        return "Diabetes before pregnancy is recorded: she is managed for diabetes, not screened for GDM."
    if spec.code == ASPIRIN_REVIEW and all(getattr(pregnancy, f) == Pregnancy.NO for f in ASPIRIN_HIGH_RISK_FIELDS):
        return "All six high-risk factors are answered no (moderate risk factors are the clinician's judgement)."
    return None
