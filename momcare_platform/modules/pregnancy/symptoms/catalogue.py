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


@dataclass(frozen=True)
class DangerSign:
    code: str
    label_en: str
    label_ur: str
    severity: str
    source: str

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "label_en": self.label_en,
            "label_ur": self.label_ur,
            "severity": self.severity,
            "source": self.source,
        }


DANGER_SIGNS: tuple[DangerSign, ...] = (
    DangerSign("vaginal_bleeding", "Vaginal bleeding", "اندام نہانی سے خون آنا", SEVERITY_EMERGENCY, PCPNC),
    DangerSign("convulsions", "Convulsions (fits)", "دورہ پڑنا (جھٹکے لگنا)", SEVERITY_EMERGENCY, PCPNC),
    DangerSign(
        "severe_headache_blurred_vision",
        "Severe headache with blurred vision",
        "شدید سر درد اور دھندلا نظر آنا",
        SEVERITY_EMERGENCY,
        PCPNC,
    ),
    DangerSign(
        "fever_too_weak",
        "Fever and too weak to get out of bed",
        "بخار اور اتنی کمزوری کہ بستر سے اٹھ نہ سکیں",
        SEVERITY_EMERGENCY,
        PCPNC,
    ),
    DangerSign("severe_abdominal_pain", "Severe abdominal pain", "پیٹ میں شدید درد", SEVERITY_EMERGENCY, PCPNC),
    DangerSign(
        "fast_difficult_breathing",
        "Fast or difficult breathing",
        "سانس تیز چلنا یا سانس لینے میں دشواری",
        SEVERITY_EMERGENCY,
        PCPNC,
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
    DangerSign("fever", "Fever", "بخار", SEVERITY_URGENT, PCPNC),
    DangerSign("abdominal_pain", "Abdominal pain", "پیٹ میں درد", SEVERITY_URGENT, PCPNC),
    DangerSign("feels_ill", "Feeling ill", "طبیعت خراب محسوس ہونا", SEVERITY_URGENT, PCPNC),
    DangerSign(
        "swelling_face_hands_legs",
        "Swelling of fingers, face or legs",
        "انگلیوں، چہرے یا ٹانگوں پر سوجن",
        SEVERITY_URGENT,
        PCPNC,
    ),
)

SIGNS_BY_CODE = {sign.code: sign for sign in DANGER_SIGNS}


def worst_severity(codes) -> str:
    worst = SEVERITY_NONE
    for code in codes:
        sign = SIGNS_BY_CODE.get(code)
        if sign is not None and _RANK[sign.severity] > _RANK[worst]:
            worst = sign.severity
    return worst


def labels(codes) -> list[str]:
    return [SIGNS_BY_CODE[c].label_en for c in codes if c in SIGNS_BY_CODE]


def catalogue_payload() -> dict:
    return {
        "signs": [sign.as_dict() for sign in DANGER_SIGNS],
        "severities": [{"code": c, "label": label} for c, label in SEVERITY_CHOICES],
        "advice": ADVICE,
        "source": "WHO, Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for essential practice, 3rd ed. (2015)",
        "notice": "Not reviewed by an obstetrician. Urdu labels are an unreviewed translation.",
    }
