"""What her app shows around a message, English and Urdu (our own words; the
Urdu is an unreviewed translation, like the rest of the app's Urdu). Never
built from her words, never sent anywhere."""

from __future__ import annotations

LANGUAGES = ("en", "ur")

# Safeguard 4: part of the status the API itself returns.
URGENT_NOTICE = {
    "en": (
        "For anything urgent use SOS, or report a danger sign in the app. Messages are read by your care team "
        "during working hours and answered within 24 hours."
    ),
    "ur": (
        "کسی بھی فوری مسئلے کے لیے SOS استعمال کریں، یا ایپ میں خطرے کی علامت کی اطلاع دیں۔ پیغامات آپ کی نگہداشت "
        "ٹیم کام کے اوقات میں پڑھتی ہے اور 24 گھنٹوں میں جواب دیتی ہے۔"
    ),
}

SENT = {
    "en": "Your message was sent. Your care team will reply within 24 hours. For anything urgent use SOS.",
    "ur": "آپ کا پیغام بھیج دیا گیا۔ آپ کی نگہداشت ٹیم 24 گھنٹوں میں جواب دے گی۔ کسی بھی فوری مسئلے کے لیے SOS استعمال کریں۔",
}

# {advice}: the catalogue's own advice line for the worst sign, without
# "your care team has been told" (a message is not a danger-sign report).
DANGER_SIGN = {
    "en": (
        "What you wrote may be a danger sign. {advice} Your care team has been shown your message as urgent, but "
        "a message is not a danger-sign report: if this is happening now, report it through the danger-sign "
        "check in the app, or press SOS."
    ),
    "ur": (
        "آپ نے جو لکھا وہ خطرے کی علامت ہو سکتی ہے۔ {advice} آپ کا پیغام آپ کی نگہداشت ٹیم کو فوری کے طور پر دکھایا گیا ہے، "
        "لیکن پیغام خطرے کی علامت کی اطلاع نہیں ہے: اگر یہ ابھی ہو رہا ہے تو ایپ میں خطرے کی علامات والے حصے سے اطلاع "
        "دیں، یا SOS دبائیں۔"
    ),
}

CRISIS = {
    "en": (
        "You are not alone. Your care team has been shown your message as urgent. Please also contact them now, "
        "or go to the nearest hospital emergency department. If you are in danger right now, press SOS."
    ),
    "ur": (
        "آپ اکیلی نہیں ہیں۔ آپ کا پیغام آپ کی نگہداشت ٹیم کو فوری کے طور پر دکھایا گیا ہے۔ براہِ کرم ابھی ان سے رابطہ بھی "
        "کریں، یا قریبی ہسپتال کے ایمرجنسی میں جائیں۔ اگر آپ اس وقت خطرے میں ہیں تو SOS دبائیں۔"
    ),
}


def pick(table: dict[str, str], language: str) -> str:
    return table.get(language) or table["en"]
