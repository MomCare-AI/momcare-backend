"""Sourced text and choice lists for her app's companions (Phase 19, P1-P3).

Every sentence below is OUR OWN wording of the cited guidance (WHO text is
CC BY-NC-SA 3.0 IGO and MomCare is commercial, design X15; NHS pages are under
the Open Government Licence, still paraphrased here). The build environment
had no network to WHO, RCOG, NHS or ACOG, so the sources are named for the
obstetric review's source check rather than re-opened page by page. The Urdu
is our own translation, not reviewed by a clinician or a professional
translator (as in the danger-sign catalogue). Not reviewed by an obstetrician.

**No numbers are judged here.** The baby-movement log has no kick-count limit
(WHO ANC 2016 B.2.1 recommends count-to-ten charts only within research; RCOG
GTG 57 and NHS advise awareness of her own baby's pattern and acting on any
reduction at once). The contraction timer does arithmetic only and states no
numeric "come in now" rule: a source's numeric wording could not be
transcribed from the source here, and an invented one would be a clinical rule
without a source (design P2, section 7).
"""

from __future__ import annotations

# ── Sources ───────────────────────────────────────────────────────────────────

WHO_ANC_B21 = (
    "WHO recommendations on antenatal care for a positive pregnancy experience (2016), rec. B.2.1: daily "
    "fetal movement counting (e.g. 'count-to-ten' charts) is recommended only in the context of rigorous research"
)
RCOG_GTG57 = "RCOG Green-top Guideline No. 57, Reduced Fetal Movements (2011)"
NHS_MOVEMENTS = "NHS, 'Your baby's movements' (nhs.uk; Open Government Licence)"
NHS_LABOUR = "NHS, 'Signs that labour has begun' (nhs.uk; Open Government Licence)"
NHS_PRETERM = "NHS, 'Premature labour and birth' (nhs.uk; Open Government Licence)"
ACOG_FAQ = "ACOG patient FAQ, 'How to tell when labor begins'"
JHPIEGO_BPCR = (
    "JHPIEGO/Maternal and Neonatal Health Program, Birth Preparedness and Complication Readiness: a matrix of "
    "shared responsibility (2001, revised 2004)"
)
WHO_PCPNC_C14 = "WHO PCPNC 3rd ed. (2015), C14 'Develop a birth and emergency plan'"
REVIEW_NOTE = "Our own wording of the sources; not reviewed by an obstetrician. The Urdu is unreviewed."

# ── Baby-movement log (P1) ────────────────────────────────────────────────────

# From 24+0 weeks (the gestation RCOG GTG 57 addresses); a reduced movement
# before that is still reported through "How are you feeling?" (my-symptoms).
MOVEMENT_LOG_FROM_WEEKS = 24

MOVEMENT_GUIDANCE = {
    "title": {"en": "Your baby's movements", "ur": "آپ کے بچے کی حرکت"},
    "points": [
        {
            "en": "There is no set number of kicks to count. Get to know your own baby's usual pattern of movements.",
            "ur": "حرکت کی کوئی مقررہ تعداد نہیں جو گننی ہو۔ اپنے بچے کی حرکت کے معمول کو پہچانیں۔",
            "source": f"{WHO_ANC_B21}; {RCOG_GTG57}",
        },
        {
            "en": "Your baby should keep moving until labour starts and during labour.",
            "ur": "بچے کو درد زہ شروع ہونے تک اور اس کے دوران حرکت کرتے رہنا چاہیے۔",
            "source": NHS_MOVEMENTS,
        },
        {
            "en": (
                "If your baby is moving less than usual, or you cannot feel any movement, contact your maternity "
                "unit straight away. Do not wait until the next day."
            ),
            "ur": "اگر بچہ معمول سے کم حرکت کر رہا ہو یا بالکل حرکت محسوس نہ ہو تو فوراً اپنے ہسپتال سے رابطہ کریں۔ اگلے دن تک انتظار نہ کریں۔",
            "source": f"{RCOG_GTG57}; {NHS_MOVEMENTS}",
        },
        {
            "en": "Do not use a home heartbeat monitor to reassure yourself; contact your maternity unit instead.",
            "ur": "تسلی کے لیے گھر پر دل کی دھڑکن سننے والا آلہ استعمال نہ کریں؛ اس کی بجائے اپنے ہسپتال سے رابطہ کریں۔",
            "source": NHS_MOVEMENTS,
        },
    ],
    "count_note": {
        "en": "You may note a count for yourself. MomCare never judges it: what matters is a change from your usual.",
        "ur": "آپ اپنے لیے گنتی لکھ سکتی ہیں۔ مام کیئر اسے نہیں جانچتا: اہم بات معمول میں تبدیلی ہے۔",
    },
}

# Shown at once when she logs "less than usual" or "none" (and the danger sign
# is filed, raising the High symptom alert).
REDUCED_ADVICE = {
    "en": "Contact your maternity unit now. Do not wait until tomorrow. Your care team has been told.",
    "ur": "ابھی اپنے ہسپتال سے رابطہ کریں۔ کل تک انتظار نہ کریں۔ آپ کی نگہداشت ٹیم کو اطلاع دے دی گئی ہے۔",
}
AS_USUAL_MESSAGE = {
    "en": "Saved. If your baby's movements ever change from usual, contact your maternity unit straight away.",
    "ur": "محفوظ ہو گیا۔ اگر کبھی بچے کی حرکت معمول سے بدل جائے تو فوراً اپنے ہسپتال سے رابطہ کریں۔",
}


def movement_guidance_payload() -> dict:
    return {
        **MOVEMENT_GUIDANCE,
        "log_from_weeks": MOVEMENT_LOG_FROM_WEEKS,
        "kick_count_limit": None,
        "reduced_advice": REDUCED_ADVICE,
        "sources": [WHO_ANC_B21, RCOG_GTG57, NHS_MOVEMENTS],
        "review": REVIEW_NOTE,
    }


# ── Contraction timer (P2) ────────────────────────────────────────────────────

TERM_WEEKS = 37  # before 37+0 completed weeks a birth is preterm (WHO definition)

LABOUR_GUIDANCE = {
    "title": {"en": "Timing your contractions", "ur": "درد زہ کے وقفے کا حساب"},
    "points": [
        {
            "en": (
                "Labour contractions come regularly and get stronger, longer and closer together. Practice "
                "tightenings (Braxton Hicks) are irregular and usually fade."
            ),
            "ur": "درد زہ باقاعدگی سے آتے ہیں اور زیادہ شدید، لمبے اور قریب قریب ہوتے جاتے ہیں۔ مشقی کھنچاؤ بے قاعدہ ہوتا ہے اور عموماً ختم ہو جاتا ہے۔",
            "source": f"{NHS_LABOUR}; {ACOG_FAQ}",
        },
        {
            "en": (
                "Phone your maternity unit for advice when your contractions are regular and getting stronger and "
                "closer together, if your waters break, or whenever you are worried. Follow what your midwife or "
                "doctor told you about when to come in."
            ),
            "ur": "جب درد باقاعدہ ہوں اور زیادہ شدید اور قریب قریب ہوتے جائیں، پانی کی تھیلی پھٹ جائے، یا جب بھی آپ پریشان ہوں تو مشورے کے لیے اپنے ہسپتال کو فون کریں۔ ہسپتال آنے کے بارے میں اپنی دائی یا ڈاکٹر کی ہدایت پر عمل کریں۔",
            "source": NHS_LABOUR,
        },
    ],
    "preterm": {
        "en": (
            "You are less than 37 weeks pregnant. If you are having contractions, period-like pains or a tightening "
            "that comes and goes, or your waters break, contact your maternity unit now: this may be early labour."
        ),
        "ur": "آپ کا حمل 37 ہفتوں سے کم ہے۔ اگر آپ کو درد زہ، ماہواری جیسا درد یا آتا جاتا کھنچاؤ ہو، یا پانی کی تھیلی پھٹ جائے تو ابھی اپنے ہسپتال سے رابطہ کریں: یہ قبل از وقت درد زہ ہو سکتا ہے۔",
        "source": NHS_PRETERM,
    },
    "danger": {
        "en": (
            "Go to hospital now -- report it under 'How are you feeling?' or press SOS -- if you have vaginal "
            "bleeding, your baby is moving less than usual, your waters break, or you have a fit or a severe "
            "headache with blurred vision."
        ),
        "ur": "اگر خون آئے، بچہ معمول سے کم حرکت کرے، پانی کی تھیلی پھٹ جائے، دورہ پڑے یا شدید سر درد کے ساتھ دھندلا نظر آئے تو ابھی ہسپتال جائیں -- 'آپ کیسا محسوس کر رہی ہیں؟' میں بتائیں یا SOS دبائیں۔",
        "source": f"{WHO_PCPNC_C14}; {NHS_LABOUR}",
    },
}
NUMBERS_NOTE = (
    "The timer shows durations and the time from the start of one contraction to the start of the next. MomCare "
    "draws no conclusion from those numbers: when to call or come in is your maternity unit's advice."
)


def labour_guidance_payload() -> dict:
    return {
        **LABOUR_GUIDANCE,
        "numbers_note": NUMBERS_NOTE,
        "preterm_before_weeks": TERM_WEEKS,
        "links": {"report_danger_sign": "/api/my-symptoms/", "sos": "/api/my-emergency/sos/"},
        "sources": [NHS_LABOUR, NHS_PRETERM, ACOG_FAQ, WHO_PCPNC_C14],
        "review": REVIEW_NOTE,
    }


# ── Birth plan (P3) ───────────────────────────────────────────────────────────

PLACE_HOSPITAL = "momcare_hospital"
PLACE_OTHER_FACILITY = "other_facility"
PLACE_HOME = "home"
PLACE_NOT_DECIDED = "not_decided"
PLACE_CHOICES = [
    (PLACE_HOSPITAL, "A hospital on MomCare"),
    (PLACE_OTHER_FACILITY, "Another health facility"),
    (PLACE_HOME, "Home"),
    (PLACE_NOT_DECIDED, "Not decided yet"),
]

ATTENDANT_NOT_DECIDED = "not_decided"
ATTENDANT_CHOICES = [
    ("doctor", "Doctor"),
    ("midwife", "Midwife"),
    ("nurse", "Nurse"),
    ("lady_health_visitor", "Lady health visitor"),
    ("other", "Other"),
    (ATTENDANT_NOT_DECIDED, "Not decided yet"),
]

TRANSPORT_NOT_DECIDED = "not_decided"
TRANSPORT_CHOICES = [
    ("ambulance", "Ambulance"),
    ("own_vehicle", "Own vehicle"),
    ("hired_vehicle", "Hired vehicle"),
    ("public_transport", "Public transport"),
    ("other", "Other"),
    (TRANSPORT_NOT_DECIDED, "Not decided yet"),
]

MONEY_CHOICES = [("yes", "Yes"), ("partly", "Partly"), ("no", "No")]

# What to have ready (PCPNC C14 "what to bring"; the ID card and a charged phone
# are our own additions for the local setting).
ITEMS = (
    (
        "maternal_record",
        "Her pregnancy record or antenatal card",
        "اپنا حمل کا ریکارڈ یا اینٹی نیٹل کارڈ",
        WHO_PCPNC_C14,
    ),
    ("id_document", "Her identity card", "اپنا شناختی کارڈ", "MomCare (local setting)"),
    (
        "baby_cloths",
        "Clean cloths to dry and wrap the baby",
        "بچے کو خشک کرنے اور لپیٹنے کے لیے صاف کپڑے",
        WHO_PCPNC_C14,
    ),
    (
        "sanitary_cloths",
        "Clean cloths or pads for after the birth",
        "پیدائش کے بعد کے لیے صاف کپڑے یا پیڈ",
        WHO_PCPNC_C14,
    ),
    ("clothes", "Clothes for her and the baby", "اپنے اور بچے کے کپڑے", WHO_PCPNC_C14),
    ("food_water", "Food and water for her and her companion", "اپنے اور ساتھی کے لیے کھانا اور پانی", WHO_PCPNC_C14),
    ("phone_charged", "A charged phone with credit", "چارج شدہ فون اور بیلنس", "MomCare (local setting)"),
)
ITEM_CODES = tuple(code for code, *_ in ITEMS)
ITEM_LABELS = {code: label for code, label, *_ in ITEMS}

BIRTH_PLAN_SOURCES = [JHPIEGO_BPCR, WHO_PCPNC_C14]


def items_payload() -> list[dict]:
    return [{"code": code, "label_en": en, "label_ur": ur, "source": source} for code, en, ur, source in ITEMS]
