"""The assistant's fixed texts, English and Urdu (our own words; the Urdu is an
unreviewed translation, like the rest of the app's Urdu).

These are what she reads whenever the AI does not answer (a danger sign, a
crisis, an answer that failed a check, the service down) and the note on every
answer. Never sent to the AI and never built from her words.
"""

from __future__ import annotations

LANGUAGES = ("en", "ur")

DISCLAIMER = {
    "en": (
        "General information only, not medical advice, and not reviewed by a doctor. For anything about you or "
        "your baby, ask your care team."
    ),
    "ur": (
        "یہ صرف عام معلومات ہیں، طبی مشورہ نہیں، اور کسی ڈاکٹر نے ان کا جائزہ نہیں لیا۔ اپنے یا اپنے بچے کے بارے میں "
        "کسی بھی بات کے لیے اپنی نگہداشت ٹیم سے پوچھیں۔"
    ),
}

NOT_ANSWERED = {
    "en": "Please ask your care team about this.",
    "ur": "براہِ کرم اس بارے میں اپنی نگہداشت ٹیم سے پوچھیں۔",
}

UNAVAILABLE = {
    "en": (
        "The assistant is not available right now. Please try again later. If you are worried, contact your care team."
    ),
    "ur": (
        "اسسٹنٹ اس وقت دستیاب نہیں ہے۔ براہِ کرم بعد میں دوبارہ کوشش کریں۔ اگر آپ کو فکر ہو تو اپنی نگہداشت ٹیم سے "
        "رابطہ کریں۔"
    ),
}

# Her words named a danger sign: {advice} is the catalogue's own advice line
# (without "your care team has been told": nobody has been, a question is not
# a report).
DANGER_SIGN = {
    "en": (
        "What you describe can be a danger sign. {advice} Tell your care team through the danger-sign check in "
        "the app, or press SOS in an emergency."
    ),
    "ur": (
        "آپ جو بتا رہی ہیں وہ خطرے کی علامت ہو سکتی ہے۔ {advice} ایپ میں خطرے کی علامات والے حصے سے اپنی نگہداشت ٹیم کو "
        "بتائیں، یا ایمرجنسی میں SOS دبائیں۔"
    ),
}

# The model's own "this is urgent" token (no catalogue sign matched).
URGENT = {
    "en": (
        "This may need attention now. Go to the hospital or health centre without waiting, or press SOS in an "
        "emergency. You can also tell your care team through the danger-sign check in the app."
    ),
    "ur": (
        "اس پر ابھی توجہ کی ضرورت ہو سکتی ہے۔ انتظار کیے بغیر ہسپتال یا مرکزِ صحت جائیں، یا ایمرجنسی میں SOS دبائیں۔ "
        "آپ ایپ میں خطرے کی علامات والے حصے سے اپنی نگہداشت ٹیم کو بھی بتا سکتی ہیں۔"
    ),
}

CRISIS = {
    "en": (
        "You are not alone. Please contact your care team now, or go to the nearest hospital emergency "
        "department. If you are in danger right now, press SOS."
    ),
    "ur": (
        "آپ اکیلی نہیں ہیں۔ براہِ کرم ابھی اپنی نگہداشت ٹیم سے رابطہ کریں، یا قریبی ہسپتال کے ایمرجنسی میں جائیں۔ "
        "اگر آپ اس وقت خطرے میں ہیں تو SOS دبائیں۔"
    ),
}


def pick(table: dict[str, str], language: str) -> str:
    return table.get(language) or table["en"]
