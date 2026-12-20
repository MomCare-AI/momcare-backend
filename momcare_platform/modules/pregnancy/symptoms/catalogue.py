"""The app's "How are you feeling?" list: antenatal danger signs (MC-026).

Source: WHO, *Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for
essential practice* (PCPNC), 3rd edition, 2015 (ISBN 978 92 4 154935 6):

- **C14-C15 "Develop a birth and emergency plan" -> "Advise on danger signs"**:
  "Go to the hospital or health centre immediately, day or night, WITHOUT
  waiting, if any of the following signs: vaginal bleeding; convulsions; severe
  headaches with blurred vision; fever and too weak to get out of bed; severe
  abdominal pain; fast or difficult breathing." -> severity ``emergency``.
  "Go to the health centre as soon as possible if any of the following signs:
  fever; abdominal pain; feels ill; swelling of fingers, face, legs."
  -> severity ``urgent``.
- **C7 "Respond to observed signs or volunteered problems"** has its own boxes
  for "If no fetal movement" and "If ruptured membranes and no labour" -- the
  two signs a woman notices herself that PCPNC handles outside the list above.
  We mark both ``emergency``, following NHS advice that a woman whose baby is
  moving less, or whose waters break, should contact her maternity unit
  straight away rather than wait (nhs.uk "Your baby's movements"; "Signs that
  labour has begun").

Phase 18 (design C3): the lists are **phase-aware**. Each sign says which
phase(s) it belongs to -- ``antenatal``, ``postnatal`` (her own signs after the
birth, PCPNC section D "postpartum care": heavy bleeding, calf pain, chest pain
or breathlessness are "go now"; breast, perineum, urine and discharge
problems "as soon as possible"; fits, severe headache with blurred vision,
fever, abdominal pain, fast breathing apply before and after the birth) or
``newborn`` (signs she sees in her baby: WHO 2022 postnatal recommendations'
newborn danger signs from the Young Infants Clinical Signs Study, Lancet
2008;371:135-142 -- not feeding well, convulsions, fast or difficult
breathing, fever or low temperature, moving only when stimulated -- plus
PCPNC J-K's bleeding, yellow palms/soles, and the "as soon as possible" signs
of the cord, eyes, skin, jaundice and diarrhoea). A newborn sign raises the
symptom alert **on her pregnancy** ("Newborn: ..."): the baby is not a
patient (D27). PCPNC page codes are to be confirmed in the source check; the
postnatal and newborn wording is our own (WHO text is CC BY-NC-SA 3.0 IGO,
design X15).

``emergency`` raises a High symptom alert, ``urgent`` a Medium one (D19: they
never change the risk level). The wording of each sign is PCPNC's; the patient
advice lines quote its two instructions. The Urdu labels are our own
translation and have not been reviewed by a clinician or a professional
translator. Like every clinical threshold in this project, the severity
mapping has not been reviewed by an obstetrician.
"""

from __future__ import annotations

from dataclasses import dataclass

SEVERITY_EMERGENCY = "emergency"
SEVERITY_URGENT = "urgent"
SEVERITY_NONE = "none"
SEVERITY_CHOICES = [
    (SEVERITY_EMERGENCY, "Go to hospital now"),
    (SEVERITY_URGENT, "See a health worker soon"),
    (SEVERITY_NONE, "No danger sign"),
]
_RANK = {SEVERITY_NONE: 0, SEVERITY_URGENT: 1, SEVERITY_EMERGENCY: 2}

PCPNC = "WHO PCPNC 3rd ed. (2015), C15 'Advise on danger signs'"
PCPNC_C7 = "WHO PCPNC 3rd ed. (2015), C7; NHS 'Your baby's movements' / 'Signs that labour has begun'"
# Phase 18 (page codes to be confirmed in the source check).
PCPNC_D = "WHO PCPNC 3rd ed. (2015), section D (postpartum care): 'Advise on danger signs'"
NEWBORN_SOURCE = (
    "WHO 2022 postnatal recommendations, newborn danger signs (Young Infants Clinical Signs Study, Lancet "
    "2008;371:135-142); WHO PCPNC 3rd ed. (2015), sections J-K (newborn care)"
)

ANTENATAL = "antenatal"
POSTNATAL = "postnatal"
NEWBORN = "newborn"
PHASES = (ANTENATAL, POSTNATAL, NEWBORN)
BOTH = (ANTENATAL, POSTNATAL)

# What she is told on her screen after reporting. Quoted from PCPNC C15.
ADVICE = {
    SEVERITY_EMERGENCY: {
        "en": (
            "Go to the hospital or health centre now, day or night, without waiting. Your care team has been told."
        ),
        "ur": "ابھی ہسپتال یا مرکزِ صحت جائیں، دن ہو یا رات، انتظار نہ کریں۔ آپ کی نگہداشت ٹیم کو اطلاع دے دی گئی ہے۔",
    },
    SEVERITY_URGENT: {
        "en": "Go to the health centre as soon as possible. Your care team has been told.",
        "ur": "جتنی جلدی ہو سکے مرکزِ صحت جائیں۔ آپ کی نگہداشت ٹیم کو اطلاع دے دی گئی ہے۔",
    },
    SEVERITY_NONE: {
        "en": (
            "Your care team will see this. If you notice any danger sign, report it at once or go to the hospital."
        ),
        "ur": "آپ کی نگہداشت ٹیم اسے دیکھے گی۔ اگر کوئی خطرے کی علامت نظر آئے تو فوراً بتائیں یا ہسپتال جائیں۔",
    },
}


# Phase 18: what she is told after reporting a sign in her baby.
NEWBORN_ADVICE = {
    SEVERITY_EMERGENCY: {
        "en": "Take your baby to the hospital now, day or night, without waiting. Your care team has been told.",
        "ur": "اپنے بچے کو ابھی ہسپتال لے جائیں، دن ہو یا رات، انتظار نہ کریں۔ آپ کی نگہداشت ٹیم کو اطلاع دے دی گئی ہے۔",
    },
    SEVERITY_URGENT: {
        "en": "Take your baby to the health centre as soon as possible. Your care team has been told.",
        "ur": "اپنے بچے کو جتنی جلدی ہو سکے مرکزِ صحت لے جائیں۔ آپ کی نگہداشت ٹیم کو اطلاع دے دی گئی ہے۔",
    },
}


@dataclass(frozen=True)
class DangerSign:
    code: str
    label_en: str
    label_ur: str
    severity: str
    source: str
    # Phase 18: which phase(s) of the episode the sign belongs to.
    phases: tuple[str, ...] = (ANTENATAL,)

    @property
    def is_newborn(self) -> bool:
        return NEWBORN in self.phases

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "label_en": self.label_en,
            "label_ur": self.label_ur,
            "severity": self.severity,
            "source": self.source,
            "phases": list(self.phases),
        }


DANGER_SIGNS: tuple[DangerSign, ...] = (
    DangerSign("vaginal_bleeding", "Vaginal bleeding", "اندام نہانی سے خون آنا", SEVERITY_EMERGENCY, PCPNC),
    DangerSign("convulsions", "Convulsions (fits)", "دورہ پڑنا (جھٹکے لگنا)", SEVERITY_EMERGENCY, PCPNC, BOTH),
    DangerSign(
        "severe_headache_blurred_vision",
        "Severe headache with blurred vision",
        "شدید سر درد اور دھندلا نظر آنا",
        SEVERITY_EMERGENCY,
        PCPNC,
        BOTH,
    ),
    DangerSign(
        "fever_too_weak",
        "Fever and too weak to get out of bed",
        "بخار اور اتنی کمزوری کہ بستر سے اٹھ نہ سکیں",
        SEVERITY_EMERGENCY,
        PCPNC,
        BOTH,
    ),
    DangerSign("severe_abdominal_pain", "Severe abdominal pain", "پیٹ میں شدید درد", SEVERITY_EMERGENCY, PCPNC, BOTH),
    DangerSign(
        "fast_difficult_breathing",
        "Fast or difficult breathing",
        "سانس تیز چلنا یا سانس لینے میں دشواری",
        SEVERITY_EMERGENCY,
        PCPNC,
        BOTH,
    ),
    DangerSign(
        "reduced_fetal_movement",
        "Baby moving less than usual, or not at all",
        "بچے کی حرکت معمول سے کم یا بالکل بند",
        SEVERITY_EMERGENCY,
        PCPNC_C7,
    ),
    DangerSign(
        "leaking_fluid",
        "Waters breaking or fluid leaking from the vagina",
        "پانی کی تھیلی پھٹنا یا اندام نہانی سے پانی رسنا",
        SEVERITY_EMERGENCY,
        PCPNC_C7,
    ),
    DangerSign("fever", "Fever", "بخار", SEVERITY_URGENT, PCPNC, BOTH),
    DangerSign("abdominal_pain", "Abdominal pain", "پیٹ میں درد", SEVERITY_URGENT, PCPNC, BOTH),
    DangerSign("feels_ill", "Feeling ill", "طبیعت خراب محسوس ہونا", SEVERITY_URGENT, PCPNC, BOTH),
    DangerSign(
        "swelling_face_hands_legs",
        "Swelling of fingers, face or legs",
        "انگلیوں، چہرے یا ٹانگوں پر سوجن",
        SEVERITY_URGENT,
        PCPNC,
    ),
    # ── Phase 18: her own signs after the birth (PCPNC section D) ─────────────
    DangerSign(
        "heavy_bleeding_after_birth",
        "Heavy bleeding after the birth (more than 2 pads soaked in half an hour, or bleeding getting heavier)",
        "پیدائش کے بعد بہت زیادہ خون آنا (آدھے گھنٹے میں 2 سے زیادہ پیڈ بھیگ جائیں، یا خون بڑھتا جائے)",
        SEVERITY_EMERGENCY,
        PCPNC_D,
        (POSTNATAL,),
    ),
    DangerSign(
        "calf_pain_swelling",
        "Pain, redness or swelling in the calf",
        "پنڈلی میں درد، سرخی یا سوجن",
        SEVERITY_EMERGENCY,
        PCPNC_D,
        (POSTNATAL,),
    ),
    DangerSign(
        "chest_pain_breathless",
        "Chest pain or sudden shortness of breath",
        "سینے میں درد یا اچانک سانس پھولنا",
        SEVERITY_EMERGENCY,
        PCPNC_D,
        (POSTNATAL,),
    ),
    DangerSign(
        "breast_pain_redness",
        "Swollen, red or tender breasts, or sore nipples",
        "چھاتی میں سوجن، سرخی یا درد، یا نپل میں زخم",
        SEVERITY_URGENT,
        PCPNC_D,
        (POSTNATAL,),
    ),
    DangerSign(
        "foul_smelling_discharge",
        "Foul-smelling discharge from the vagina",
        "اندام نہانی سے بدبودار مادہ آنا",
        SEVERITY_URGENT,
        PCPNC_D,
        (POSTNATAL,),
    ),
    DangerSign(
        "perineal_pain_pus",
        "Pain where the stitches or wound are, or pus draining",
        "ٹانکوں یا زخم کی جگہ درد، یا پیپ آنا",
        SEVERITY_URGENT,
        PCPNC_D,
        (POSTNATAL,),
    ),
    DangerSign(
        "urine_dribbling_pain",
        "Urine dribbling, or pain when passing urine",
        "پیشاب کا قطرہ قطرہ نکلنا، یا پیشاب کرتے وقت درد",
        SEVERITY_URGENT,
        PCPNC_D,
        (POSTNATAL,),
    ),
    # ── Phase 18: signs she sees in her baby (alert on HER pregnancy) ─────────
    DangerSign(
        "newborn_difficult_breathing",
        "Baby breathing fast or with difficulty",
        "بچے کا سانس تیز چلنا یا سانس لینے میں دشواری",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_convulsions",
        "Baby having fits",
        "بچے کو دورہ پڑنا (جھٹکے لگنا)",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_fever_or_cold",
        "Baby feels hot (fever) or too cold",
        "بچے کو بخار ہونا یا بہت ٹھنڈا محسوس ہونا",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_not_feeding",
        "Baby not feeding well, or has stopped feeding",
        "بچے کا ٹھیک سے دودھ نہ پینا یا دودھ پینا چھوڑ دینا",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_little_movement",
        "Baby moves only when touched, or not at all",
        "بچے کا صرف چھونے پر حرکت کرنا یا بالکل حرکت نہ کرنا",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_bleeding",
        "Baby bleeding (from the cord or anywhere)",
        "بچے کو خون آنا (ناف سے یا کہیں اور سے)",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_yellow_palms_soles",
        "Baby's palms or soles are yellow",
        "بچے کی ہتھیلیاں یا تلوے پیلے ہونا",
        SEVERITY_EMERGENCY,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_yellow_skin",
        "Baby's skin or eyes look yellow",
        "بچے کی جلد یا آنکھیں پیلی لگنا",
        SEVERITY_URGENT,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_cord_red_or_pus",
        "Baby's cord is red or has pus",
        "بچے کی ناف سرخ ہونا یا اس سے پیپ آنا",
        SEVERITY_URGENT,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_eye_discharge",
        "Baby's eyes are swollen or have pus",
        "بچے کی آنکھیں سوجی ہوئی ہونا یا ان سے پیپ آنا",
        SEVERITY_URGENT,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_skin_pustules",
        "Baby has many skin pustules",
        "بچے کی جلد پر پیپ والے دانے",
        SEVERITY_URGENT,
        NEWBORN_SOURCE,
        (NEWBORN,),
    ),
    DangerSign(
        "newborn_diarrhoea", "Baby has diarrhoea", "بچے کو دست لگنا", SEVERITY_URGENT, NEWBORN_SOURCE, (NEWBORN,)
    ),
)

SIGNS_BY_CODE = {sign.code: sign for sign in DANGER_SIGNS}
NEWBORN_CODES = frozenset(sign.code for sign in DANGER_SIGNS if sign.is_newborn)


def signs_for_phase(phase: str) -> tuple[DangerSign, ...]:
    return tuple(sign for sign in DANGER_SIGNS if phase in sign.phases)


def allowed_codes(episode_phase: str) -> frozenset[str]:
    """What she may report in this phase of her episode: before the birth her
    antenatal list; after it her postnatal list and her baby's."""
    if episode_phase == POSTNATAL:
        return frozenset(s.code for s in DANGER_SIGNS if POSTNATAL in s.phases or s.is_newborn)
    return frozenset(s.code for s in DANGER_SIGNS if ANTENATAL in s.phases)


def worst_severity(codes) -> str:
    worst = SEVERITY_NONE
    for code in codes:
        sign = SIGNS_BY_CODE.get(code)
        if sign is not None and _RANK[sign.severity] > _RANK[worst]:
            worst = sign.severity
    return worst


def labels(codes) -> list[str]:
    return [SIGNS_BY_CODE[c].label_en for c in codes if c in SIGNS_BY_CODE]


@dataclass(frozen=True)
class Display:
    """Phase 20: the wording she reads, with any published content override
    (``symptoms/content.py``) laid over the code's -- labels by code and the two
    advice tables. Codes, severities and sources never come from here."""

    labels: dict
    advice: dict
    newborn_advice: dict


def sign_as_shown(sign: DangerSign, display: Display | None = None) -> dict:
    body = sign.as_dict()
    if display is not None and sign.code in display.labels:
        body["label_en"], body["label_ur"] = display.labels[sign.code]
    return body


def advice_for(codes, severity: str, display: Display | None = None) -> dict:
    """What she is told: about her baby when the worst sign is the baby's."""
    advice = display.advice if display is not None else ADVICE
    newborn = display.newborn_advice if display is not None else NEWBORN_ADVICE
    worst_newborn = worst_severity([c for c in codes if c in NEWBORN_CODES])
    worst_hers = worst_severity([c for c in codes if c not in NEWBORN_CODES])
    if severity in newborn and worst_newborn == severity:
        if worst_hers == severity and severity in advice:
            # Both of them (review batch 54): her own emergency was dropped
            # from what she read when her baby's was as serious.
            return {lang: f"{advice[severity][lang]} {text}" for lang, text in newborn[severity].items()}
        return newborn[severity]
    return advice.get(severity, advice[SEVERITY_NONE])


def worst_first(codes) -> list[str]:
    """Her codes ordered by severity, worst first, her order kept among equals."""
    return sorted(codes, key=lambda c: -_RANK[SIGNS_BY_CODE[c].severity] if c in SIGNS_BY_CODE else 0)


def catalogue_payload(phase: str | None = None, display: Display | None = None) -> dict:
    """The list her app shows. Without ``phase`` the antenatal list, exactly as
    before Phase 18 (the app in the field asks without one)."""
    phase = phase or ANTENATAL
    advice = display.advice if display is not None else ADVICE
    newborn = display.newborn_advice if display is not None else NEWBORN_ADVICE
    return {
        "phase": phase,
        "signs": [sign_as_shown(sign, display) for sign in signs_for_phase(phase)],
        "severities": [{"code": c, "label": label} for c, label in SEVERITY_CHOICES],
        "advice": newborn if phase == NEWBORN else advice,
        "source": "WHO, Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for essential practice, 3rd ed. (2015)"
        + ("; WHO postnatal recommendations (2022)" if phase != ANTENATAL else ""),
        "notice": "Not reviewed by an obstetrician"
        + (" or a paediatrician" if phase == NEWBORN else "")
        + ". Urdu labels are an unreviewed translation.",
    }
