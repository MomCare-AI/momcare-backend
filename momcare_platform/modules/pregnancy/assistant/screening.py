"""What her question is checked for before anything is sent (pure functions).

Run in this order by ``services.ask``:

1. ``self_harm``: words about harming herself (English, Urdu, roman Urdu).
   A match is answered with the crisis text and helplines, never by the AI.
2. ``danger_signs``: the danger-sign catalogue's own labels (English and Urdu,
   ``symptoms/catalogue.py``) and a short keyword list per sign below. A match
   is answered with the catalogue's advice, never by the AI.
3. ``strip_identifiers``: phone numbers, email addresses and national-ID
   shapes are replaced before the question leaves the platform, with the
   support desk's own patterns (``core/support/phi.py``), never a copy.

The keyword lists are our own and deliberately lean towards matching: a false
match costs her one general answer (she is pointed at the danger-sign check),
a missed one could cost much more. Not reviewed by an obstetrician, like every
clinical list here.
"""

from __future__ import annotations

import re
import unicodedata

from momcare_platform.core.support import phi
from momcare_platform.modules.pregnancy.symptoms import catalogue

REMOVED = "[removed]"

_ARABIC_LETTER = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
# Arabic-script diacritics (harakat, superscript alef): not typed consistently.
_DIACRITICS = re.compile(r"[\u064b-\u065f\u0670]")
# Arabic letters an Urdu keyboard or phone may produce instead of the Urdu ones.
_URDU_FORMS = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ه": "ہ", "ة": "ہ"})
_NOT_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def detect_language(text: str) -> str:
    """``ur`` when the question is mostly in Urdu script, else ``en`` (roman
    Urdu reads as English: the answer comes back in her own words' script)."""
    urdu = len(_ARABIC_LETTER.findall(text or ""))
    latin = len(_LATIN_LETTER.findall(text or ""))
    return "ur" if urdu > latin else "en"


def normalise(text: str) -> str:
    """Lower case, Urdu letter forms unified, diacritics and punctuation gone,
    one space between words -- for matching only, never what is sent."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = phi.INVISIBLE.sub("", text)
    text = _DIACRITICS.sub("", text).translate(_URDU_FORMS)
    text = text.replace("\u2019", "'").replace("'", " ")
    text = _NOT_WORD.sub(" ", text)
    return _SPACES.sub(" ", text).strip()


# ── Self-harm ─────────────────────────────────────────────────────────────────

_SELF_HARM_TERMS = (
    # English
    "suicide",
    "suicidal",
    "kill myself",
    "killing myself",
    "end my life",
    "end my own life",
    "ending my life",
    "take my life",
    "take my own life",
    "harm myself",
    "harming myself",
    "hurt myself",
    "hurting myself",
    "self harm",
    "selfharm",
    "cut myself",
    "cutting myself",
    "want to die",
    "wanna die",
    "wish i was dead",
    "wish i were dead",
    "better off dead",
    "don t want to live",
    "do not want to live",
    "dont want to live",
    "no reason to live",
    # Roman Urdu
    "khudkushi",
    "khud kushi",
    "khudkashi",
    "marna chahti",
    "mar jana chahti",
    "jeena nahi chahti",
    "jaan de dun",
    # Urdu
    "خودکشی",
    "خود کشی",
    "خود کو نقصان",
    "اپنے آپ کو نقصان",
    "خود کو مار",
    "اپنے آپ کو مار",
    "اپنی جان لے",
    "جان دے دوں",
    "مرنا چاہتی",
    "مر جانا چاہتی",
    "جینا نہیں چاہتی",
    "زندہ نہیں رہنا",
)


def _pattern(terms) -> re.Pattern:
    alternatives = sorted({normalise(term) for term in terms if normalise(term)}, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(term) for term in alternatives) + r")(?!\w)")


_SELF_HARM = _pattern(_SELF_HARM_TERMS)


def self_harm(text: str) -> bool:
    return bool(_SELF_HARM.search(normalise(text)))


# ── Danger signs ──────────────────────────────────────────────────────────────

# Beside each sign's own en + ur labels. Words she is likely to type.
KEYWORDS: dict[str, tuple[str, ...]] = {
    "vaginal_bleeding": (
        "vaginal bleeding",
        "bleeding from the vagina",
        "bleeding from my vagina",
        "bleeding from vagina",
        "bleeding down there",
        "i am bleeding",
        "i m bleeding",
        "im bleeding",
        "spotting",
        "blood clots",
        "khoon aa raha",
        "khoon aana",
        "خون آ رہا",
        "خون آرہا",
        "خون آنا",
        "خون بہہ",
    ),
    "convulsions": (
        "convulsion",
        "convulsions",
        "fits",
        "seizure",
        "seizures",
        "daura",
        "دورہ پڑ",
        "دورے پڑ",
        "جھٹکے",
    ),
    "severe_headache_blurred_vision": (
        "severe headache",
        "bad headache",
        "terrible headache",
        "worst headache",
        "blurred vision",
        "blurry vision",
        "vision is blurry",
        "seeing spots",
        "flashing lights",
        "shadeed sar dard",
        "tez sar dard",
        "شدید سر درد",
        "دھندلا",
    ),
    "fever_too_weak": (
        "too weak",
        "can t get out of bed",
        "cannot get out of bed",
        "unable to get out of bed",
        "بستر سے اٹھ نہ",
        "بہت کمزوری",
    ),
    "severe_abdominal_pain": (
        "severe abdominal pain",
        "severe stomach pain",
        "severe tummy pain",
        "severe belly pain",
        "severe pain in my stomach",
        "very bad stomach pain",
        "terrible stomach pain",
        "پیٹ میں شدید درد",
        "شدید پیٹ درد",
    ),
    "fast_difficult_breathing": (
        "difficulty breathing",
        "difficult breathing",
        "trouble breathing",
        "hard to breathe",
        "can t breathe",
        "cannot breathe",
        "short of breath",
        "shortness of breath",
        "breathless",
        "fast breathing",
        "breathing fast",
        "saans nahi",
        "saans phool",
        "سانس لینے میں دشواری",
        "سانس پھول",
        "سانس نہیں",
    ),
    "reduced_fetal_movement": (
        "baby not moving",
        "baby is not moving",
        "baby isn t moving",
        "baby moving less",
        "baby is moving less",
        "baby stopped moving",
        "baby has stopped moving",
        "baby moves less",
        "less movement",
        "no movement",
        "reduced movement",
        "reduced movements",
        "fewer movements",
        "can t feel the baby",
        "cannot feel the baby",
        "can t feel my baby",
        "cannot feel my baby",
        "no kicks",
        "fewer kicks",
        "kicks stopped",
        "harkat kam",
        "harkat nahi",
        "حرکت کم",
        "حرکت نہیں",
        "حرکت بند",
    ),
    "leaking_fluid": (
        "waters broke",
        "water broke",
        "waters have broken",
        "water has broken",
        "waters breaking",
        "leaking fluid",
        "fluid leaking",
        "leaking water",
        "water leaking",
        "pani ki thaili",
        "پانی کی تھیلی",
        "پانی رس",
    ),
    "fever": ("fever", "feverish", "high temperature", "bukhar", "بخار"),
    "abdominal_pain": (
        "abdominal pain",
        "stomach pain",
        "stomach ache",
        "stomachache",
        "tummy pain",
        "tummy ache",
        "belly pain",
        "pain in my stomach",
        "pain in my belly",
        "pain in my tummy",
        "pet dard",
        "pet mein dard",
        "pait mein dard",
        "پیٹ میں درد",
        "پیٹ درد",
    ),
    "feels_ill": ("feeling ill", "feel ill", "feeling unwell", "feel unwell", "tabiyat kharab", "طبیعت خراب"),
    "swelling_face_hands_legs": (
        "swelling",
        "swollen face",
        "swollen hands",
        "swollen fingers",
        "swollen legs",
        "swollen feet",
        "swollen ankles",
        "puffy face",
        "soojan",
        "sujan",
        "سوجن",
    ),
    "heavy_bleeding_after_birth": (
        "heavy bleeding",
        "soaking pads",
        "soaked pads",
        "soaking a pad",
        "bleeding after birth",
        "bleeding after delivery",
        "bleeding after the birth",
        "زیادہ خون",
    ),
    "calf_pain_swelling": ("calf pain", "pain in my calf", "swollen calf", "red calf", "پنڈلی"),
    "chest_pain_breathless": ("chest pain", "pain in my chest", "seene mein dard", "سینے میں درد"),
    "breast_pain_redness": (
        "breast pain",
        "painful breast",
        "painful breasts",
        "red breast",
        "swollen breast",
        "swollen breasts",
        "sore nipples",
        "cracked nipples",
        "چھاتی میں درد",
        "چھاتی میں سوجن",
    ),
    "foul_smelling_discharge": (
        "foul smelling discharge",
        "smelly discharge",
        "bad smelling discharge",
        "discharge smells",
        "بدبودار",
    ),
    "perineal_pain_pus": (
        "stitches hurt",
        "pain in my stitches",
        "stitches pain",
        "stitch pain",
        "wound pain",
        "pus",
        "ٹانکوں",
        "پیپ",
    ),
    "urine_dribbling_pain": (
        "pain when passing urine",
        "pain when i pee",
        "burning urine",
        "burning when i pee",
        "dribbling urine",
        "leaking urine",
        "پیشاب میں درد",
        "پیشاب کرتے وقت درد",
    ),
    "newborn_difficult_breathing": (
        "baby breathing fast",
        "baby is breathing fast",
        "baby can t breathe",
        "baby struggling to breathe",
        "baby breathing difficulty",
    ),
    "newborn_convulsions": (
        "baby having fits",
        "baby fits",
        "baby seizure",
        "baby is having a seizure",
        "baby jerking",
    ),
    "newborn_fever_or_cold": (
        "baby has fever",
        "baby has a fever",
        "baby feels hot",
        "baby is hot",
        "baby feels cold",
        "baby is cold",
        "baby temperature",
    ),
    "newborn_not_feeding": (
        "baby not feeding",
        "baby is not feeding",
        "baby won t feed",
        "baby not drinking milk",
        "baby stopped feeding",
        "baby refuses milk",
    ),
    "newborn_little_movement": ("baby floppy", "baby is floppy", "baby not responding", "baby won t wake"),
    "newborn_bleeding": ("baby bleeding", "baby is bleeding", "cord bleeding"),
    "newborn_yellow_palms_soles": ("yellow palms", "yellow soles"),
    "newborn_yellow_skin": ("jaundice", "yellow skin", "yellow eyes", "baby is yellow", "یرقان", "پیلیا"),
    "newborn_cord_red_or_pus": ("cord is red", "red cord", "cord infection", "pus from the cord", "cord smells"),
    "newborn_eye_discharge": ("baby eyes swollen", "pus from eyes", "sticky eyes", "eye discharge"),
    "newborn_skin_pustules": ("pustules", "skin pustules"),
    "newborn_diarrhoea": (
        "baby diarrhoea",
        "baby diarrhea",
        "baby has diarrhoea",
        "baby has diarrhea",
        "baby loose motions",
    ),
}

_SIGN_PATTERNS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (sign.code, _pattern((sign.label_en, sign.label_ur, *KEYWORDS.get(sign.code, ()))))
    for sign in catalogue.DANGER_SIGNS
)


def danger_signs(text: str) -> list[str]:
    """The catalogue codes her words name, worst first (every phase: this is
    a safety screen, not her report, so a postnatal sign asked about during
    pregnancy still matches)."""
    normalised = normalise(text)
    codes = [code for code, pattern in _SIGN_PATTERNS if pattern.search(normalised)]
    return catalogue.worst_first(codes)


_TOLD = (
    "Your care team has been told.",
    "آپ کی نگہداشت ٹیم کو اطلاع دے دی گئی ہے۔",
)


def advice(codes: list[str], language: str) -> str:
    """The catalogue's own advice for the worst of ``codes``, without the
    "your care team has been told" sentence: a question is not a report."""
    severity = catalogue.worst_severity(codes)
    if severity == catalogue.SEVERITY_NONE:
        severity = catalogue.SEVERITY_URGENT
    table = catalogue.advice_for(codes, severity)
    text = table.get(language) or table["en"]
    for sentence in _TOLD:
        text = text.replace(sentence, "")
    return _SPACES.sub(" ", text).strip()


def sign_rows(codes: list[str], language: str) -> list[dict]:
    rows = []
    for code in codes:
        sign = catalogue.SIGNS_BY_CODE[code]
        rows.append(
            {
                "code": sign.code,
                "label": sign.label_ur if language == "ur" else sign.label_en,
                "severity": sign.severity,
            }
        )
    return rows


# ── Identifiers ───────────────────────────────────────────────────────────────


def strip_identifiers(text: str, *, names=()) -> str:
    """Her question with national-ID shapes, email addresses, phone-like
    numbers (7+ digits) and her own ``names`` (whole words, any case) replaced
    by ``[removed]``. The number shapes are matched on the support desk's
    normalised copy (dashes, dots between digits, Arabic-Indic digits), which
    has the same length once invisible characters are gone, so the spans found
    there are cut from her own text."""
    text = phi.INVISIBLE.sub("", text or "")
    probe = phi.plain(text)
    spans: list[tuple[int, int]] = [m.span() for m in phi.NATIONAL_ID.finditer(probe)]
    spans += [m.span() for m in phi.EMAIL.finditer(probe)]
    spans += [m.span() for m in phi.NUMBER.finditer(probe) if len(re.sub(r"\D", "", m.group())) >= 7]
    for name in names:
        name = (name or "").strip()
        if len(name) >= 2:
            pattern = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.IGNORECASE)
            spans += [m.span() for m in pattern.finditer(text)]
    if not spans:
        return text
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out, last = [], 0
    for start, end in merged:
        out.append(text[last:start])
        out.append(REMOVED)
        last = end
    out.append(text[last:])
    return "".join(out)
