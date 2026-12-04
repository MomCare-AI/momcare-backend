"""The first weekly pregnancy content (Phase 20, design P5), loaded by a data
migration into ``WeeklyContent`` -- the code default the content console
overrides.

One entry per week is the *shape* (pregnancy weeks 4-42, postnatal weeks 1-6);
this seed covers only the weeks where a named source gives her something to do
or to know that week: the WHO eight-contact schedule (12, 20, 26, 30, 34, 36,
38, 40 weeks), iron and folic acid, early ultrasound, first movements, the
24-week movement awareness and GDM screening window, sleeping on her side from
28 weeks, the birth plan, the danger signs, term and the signs of labour, and
the WHO 2022 postnatal contacts. **Writing the other weeks is content work**
(through the console, with approval), not something to fill with invented
facts. A week without an entry answers ``null`` and her app shows the week's
tips instead.

Every sentence is our own wording of the named source (WHO text is CC BY-NC-SA
3.0 IGO: facts cited, never quoted -- design X15). The Urdu is our own
translation, not reviewed by a clinician or a professional translator; the
content as a whole has not been reviewed by an obstetrician. No Urdu recording
exists yet (the audio slot is filled by a platform admin's upload).

Kept in a module (not inline in the migration) so the tests and the design doc
read the same list the migration loads.
"""

from momcare_platform.modules.pregnancy.guidance.tips_seed import (
    NHS_LABOUR,
    NHS_MOVEMENTS,
    NHS_STILLBIRTH,
    WHO_ANC_2016,
    WHO_PCPNC,
)

WHO_ANC_CONTACTS = (
    "WHO recommendations on antenatal care for a positive pregnancy experience (2016): the eight-contact model",
    WHO_ANC_2016[1],
)
WHO_ANC_NAUSEA = ("WHO antenatal care recommendations (2016), rec. D.1 (nausea and vomiting)", WHO_ANC_2016[1])
WHO_ANC_IFA = ("WHO antenatal care recommendations (2016), rec. A.2.1 (daily iron and folic acid)", WHO_ANC_2016[1])
WHO_ANC_FIRST = (
    "WHO antenatal care recommendations (2016): first contact by 12 weeks; rec. B.2.4 (one ultrasound before 24 weeks)",
    WHO_ANC_2016[1],
)
MOVEMENTS_24 = (
    "NHS: Your baby's movements; RCOG Green-top Guideline No. 57 (2011); ADA Standards of Care 2025, section 2 "
    "(GDM screening at 24-28 weeks)",
    NHS_MOVEMENTS[1],
)
WHO_ANC_DANGER = (
    "WHO antenatal care recommendations (2016); WHO PCPNC 3rd ed. (2015), C15 danger signs",
    WHO_ANC_2016[1],
)
BIRTH_PLAN = (
    "JHPIEGO/MNH Birth Preparedness and Complication Readiness (2001, rev. 2004); WHO PCPNC 3rd ed. (2015), C14",
    WHO_PCPNC[1],
)
PCPNC_DANGER = ("WHO PCPNC 3rd ed. (2015), C15 'Advise on danger signs'", WHO_PCPNC[1])
PCPNC_BRING = (
    "WHO antenatal care recommendations (2016); WHO PCPNC 3rd ed. (2015), C14 (what to bring)",
    WHO_PCPNC[1],
)
TERM_LABOUR = ("NHS: Signs that labour has begun; WHO definition of term (37 completed weeks)", NHS_LABOUR[1])
WHO_PNC_2022 = (
    "WHO recommendations on maternal and newborn care for a positive postnatal experience (2022); WHO PCPNC (2015)",
    "https://www.who.int/publications/i/item/9789240045989",
)
WHO_PNC_FEEDING = (
    "WHO recommendations on maternal and newborn care for a positive postnatal experience (2022): breastfeeding",
    "https://www.who.int/publications/i/item/9789240045989",
)
NHS_POSTNATAL_MOOD = (
    "NHS: Postnatal depression (baby blues)",
    "https://www.nhs.uk/mental-health/conditions/post-natal-depression/overview/",
)
WHO_PNC_SIX_WEEKS = (
    "WHO postnatal recommendations (2022): the six-week contact; WHO Medical eligibility criteria (2015)",
    "https://www.who.int/publications/i/item/9789240045989",
)

STAGE_PREGNANCY = "pregnancy"
STAGE_POSTNATAL = "postnatal"

# (stage, week, title_en, body_en, title_ur, body_ur, (source_name, source_url))
WEEKS = [
    (
        STAGE_PREGNANCY,
        6,
        "Feeling sick in early pregnancy",
        "Nausea is common in early pregnancy and usually eases later on. WHO lists ginger, chamomile, vitamin B6 "
        "and acupuncture as options that may help, depending on what you prefer. Ask your care team before taking "
        "any medicine or supplement, and tell them at once if you cannot keep food or drink down.",
        "حمل کے شروع میں متلی",
        "حمل کے شروع میں متلی عام ہے اور عموماً بعد میں کم ہو جاتی ہے۔ عالمی ادارۂ صحت کے مطابق ادرک، بابونہ، وٹامن بی 6 "
        "اور ایکوپنکچر آپ کی پسند کے مطابق مددگار ہو سکتے ہیں۔ کوئی بھی دوا یا سپلیمنٹ لینے سے پہلے اپنی نگہداشت ٹیم سے "
        "پوچھیں، اور اگر آپ کچھ بھی کھا پی نہ سکیں تو فوراً انہیں بتائیں۔",
        WHO_ANC_NAUSEA,
    ),
    (
        STAGE_PREGNANCY,
        8,
        "Iron and folic acid every day",
        "WHO recommends a daily iron and folic acid supplement throughout pregnancy, to protect you from anaemia "
        "and your baby from some birth defects. Take the tablets your care team gives you every day, and tell them "
        "if the tablets upset your stomach.",
        "روزانہ آئرن اور فولک ایسڈ",
        "عالمی ادارۂ صحت پورے حمل کے دوران روزانہ آئرن اور فولک ایسڈ کی گولی تجویز کرتا ہے، تاکہ آپ خون کی کمی سے اور آپ کا "
        "بچہ بعض پیدائشی نقائص سے محفوظ رہے۔ اپنی نگہداشت ٹیم کی دی ہوئی گولیاں ہر روز لیں، اور اگر ان سے معدہ خراب ہو تو "
        "انہیں بتائیں۔",
        WHO_ANC_IFA,
    ),
    (
        STAGE_PREGNANCY,
        12,
        "Your first antenatal contact",
        "WHO advises a first antenatal contact by 12 weeks and at least eight contacts during pregnancy. WHO also "
        "recommends one ultrasound scan before 24 weeks, to date the pregnancy and see how many babies you are "
        "carrying. If you have not been seen yet, book a visit now.",
        "آپ کا پہلا معائنہ",
        "عالمی ادارۂ صحت کے مطابق پہلا معائنہ 12 ہفتوں تک اور حمل کے دوران کم از کم آٹھ معائنے ہونے چاہئیں۔ عالمی ادارۂ صحت "
        "24 ہفتوں سے پہلے ایک الٹراساؤنڈ کی بھی سفارش کرتا ہے تاکہ حمل کی مدت اور بچوں کی تعداد معلوم ہو سکے۔ اگر آپ کا ابھی "
        "تک معائنہ نہیں ہوا تو ابھی وقت لیں۔",
        WHO_ANC_FIRST,
    ),
    (
        STAGE_PREGNANCY,
        16,
        "Your baby's first movements",
        "Many women first feel their baby move between about 16 and 24 weeks; it can feel like fluttering. Over the "
        "coming weeks, get to know your own baby's pattern of movements.",
        "بچے کی پہلی حرکت",
        "زیادہ تر خواتین اپنے بچے کی پہلی حرکت تقریباً 16 سے 24 ہفتوں کے درمیان محسوس کرتی ہیں؛ یہ پھڑپھڑاہٹ جیسی لگ سکتی "
        "ہے۔ آنے والے ہفتوں میں اپنے بچے کی حرکت کا معمول پہچانیں۔",
        NHS_MOVEMENTS,
    ),
    (
        STAGE_PREGNANCY,
        20,
        "Your second contact",
        "WHO's schedule places the second antenatal contact at 20 weeks. Your care team will check your blood "
        "pressure and how your baby is growing. Bring your questions and your antenatal card.",
        "دوسرا معائنہ",
        "عالمی ادارۂ صحت کے شیڈول میں دوسرا معائنہ 20 ہفتوں پر ہے۔ آپ کی نگہداشت ٹیم آپ کا بلڈ پریشر اور بچے کی نشوونما دیکھے "
        "گی۔ اپنے سوالات اور اپنا معائنہ کارڈ ساتھ لائیں۔",
        WHO_ANC_CONTACTS,
    ),
    (
        STAGE_PREGNANCY,
        24,
        "Know your baby's movements",
        "From 24 weeks, if your baby moves less than usual, or you feel no movement, contact your maternity unit at "
        "once, day or night; do not wait until the next day. There is no set number of kicks to count: what matters "
        "is a change from your baby's usual pattern. Between 24 and 28 weeks your care team may also test you for "
        "diabetes in pregnancy.",
        "بچے کی حرکت پہچانیں",
        "24 ہفتوں سے، اگر بچے کی حرکت معمول سے کم ہو یا بالکل محسوس نہ ہو تو دن ہو یا رات فوراً اپنے زچگی وارڈ سے رابطہ کریں؛ "
        "اگلے دن کا انتظار نہ کریں۔ گننے کے لیے کوئی مقررہ تعداد نہیں: اصل بات بچے کے معمول میں تبدیلی ہے۔ 24 سے 28 ہفتوں کے "
        "درمیان آپ کی نگہداشت ٹیم حمل کی ذیابیطس کا ٹیسٹ بھی کر سکتی ہے۔",
        MOVEMENTS_24,
    ),
    (
        STAGE_PREGNANCY,
        26,
        "Your third contact",
        "WHO's schedule places the third antenatal contact at 26 weeks. Keep taking your iron and folic acid, and "
        "report danger signs such as a severe headache with blurred vision, or swelling of your face or fingers, "
        "straight away.",
        "تیسرا معائنہ",
        "عالمی ادارۂ صحت کے شیڈول میں تیسرا معائنہ 26 ہفتوں پر ہے۔ آئرن اور فولک ایسڈ لیتی رہیں، اور خطرے کی علامات جیسے "
        "دھندلی نظر کے ساتھ شدید سر درد، یا چہرے یا انگلیوں کی سوجن فوراً بتائیں۔",
        WHO_ANC_DANGER,
    ),
    (
        STAGE_PREGNANCY,
        28,
        "Go to sleep on your side",
        "From 28 weeks, go to sleep on your side, not on your back: this lowers the risk of stillbirth. If you wake "
        "up on your back, simply turn onto your side.",
        "کروٹ کے بل سوئیں",
        "28 ہفتوں سے کمر کے بل نہیں بلکہ کروٹ کے بل سوئیں: اس سے مردہ بچے کی پیدائش کا خطرہ کم ہوتا ہے۔ اگر آنکھ کھلے اور آپ "
        "کمر کے بل ہوں تو بس کروٹ بدل لیں۔",
        NHS_STILLBIRTH,
    ),
    (
        STAGE_PREGNANCY,
        30,
        "Your fourth contact and your birth plan",
        "WHO's schedule places the fourth antenatal contact at 30 weeks. Now is a good time to make your birth plan: "
        "where you will give birth, who will go with you, how you will get there, money set aside and a possible "
        "blood donor. You can write it in the app's birth plan.",
        "چوتھا معائنہ اور پیدائش کا منصوبہ",
        "عالمی ادارۂ صحت کے شیڈول میں چوتھا معائنہ 30 ہفتوں پر ہے۔ اب اپنی پیدائش کا منصوبہ بنانے کا اچھا وقت ہے: بچہ کہاں "
        "پیدا ہوگا، کون ساتھ جائے گا، وہاں کیسے پہنچیں گی، رقم کا انتظام اور ممکنہ خون دینے والا۔ آپ یہ ایپ کے پیدائشی منصوبے "
        "میں لکھ سکتی ہیں۔",
        BIRTH_PLAN,
    ),
    (
        STAGE_PREGNANCY,
        32,
        "Danger signs: go now",
        "Go to the hospital at once, day or night, if you have vaginal bleeding, fits, a severe headache with "
        "blurred vision, fever and feel too weak to get out of bed, severe abdominal pain, or fast or difficult "
        "breathing. Report them in the app too, so your care team is told.",
        "خطرے کی علامات: فوراً جائیں",
        "اگر اندام نہانی سے خون آئے، دورہ پڑے، دھندلی نظر کے ساتھ شدید سر درد ہو، بخار ہو اور بستر سے اٹھنے کی ہمت نہ ہو، پیٹ "
        "میں شدید درد ہو، یا سانس تیز یا مشکل ہو تو دن ہو یا رات فوراً ہسپتال جائیں۔ ایپ میں بھی بتائیں تاکہ آپ کی نگہداشت ٹیم کو "
        "اطلاع ہو جائے۔",
        PCPNC_DANGER,
    ),
    (
        STAGE_PREGNANCY,
        34,
        "Your fifth contact",
        "WHO's schedule places the fifth antenatal contact at 34 weeks. Check that your transport and the person "
        "going with you are ready, and keep your antenatal card with you.",
        "پانچواں معائنہ",
        "عالمی ادارۂ صحت کے شیڈول میں پانچواں معائنہ 34 ہفتوں پر ہے۔ دیکھ لیں کہ سواری اور آپ کے ساتھ جانے والا شخص تیار ہیں، "
        "اور اپنا معائنہ کارڈ ساتھ رکھیں۔",
        WHO_ANC_CONTACTS,
    ),
    (
        STAGE_PREGNANCY,
        36,
        "Your sixth contact and what to bring",
        "WHO's schedule places the sixth antenatal contact at 36 weeks. Pack what you will need for the birth: your "
        "antenatal card and ID card, clean cloths for you and your baby, and a charged phone.",
        "چھٹا معائنہ اور ساتھ لے جانے کا سامان",
        "عالمی ادارۂ صحت کے شیڈول میں چھٹا معائنہ 36 ہفتوں پر ہے۔ پیدائش کے لیے ضروری سامان تیار رکھیں: معائنہ کارڈ اور "
        "شناختی کارڈ، اپنے اور بچے کے لیے صاف کپڑے، اور چارج کیا ہوا فون۔",
        PCPNC_BRING,
    ),
    (
        STAGE_PREGNANCY,
        37,
        "Full term and the signs of labour",
        "From 37 weeks your baby is full term. Signs that labour may be starting include regular tightenings that "
        "grow stronger, a 'show' of mucus, and your waters breaking. If your waters break, or you bleed, contact "
        "your maternity unit at once.",
        "پوری مدت اور درد زہ کی علامات",
        "37 ہفتوں سے آپ کا بچہ پوری مدت کا ہے۔ درد زہ شروع ہونے کی علامات میں باقاعدہ کھنچاؤ جو بڑھتا جائے، لیسدار مادے کا آنا، "
        "اور پانی کی تھیلی پھٹنا شامل ہیں۔ اگر پانی کی تھیلی پھٹ جائے یا خون آئے تو فوراً اپنے زچگی وارڈ سے رابطہ کریں۔",
        TERM_LABOUR,
    ),
    (
        STAGE_PREGNANCY,
        38,
        "Your seventh contact",
        "WHO's schedule places the seventh antenatal contact at 38 weeks. Keep your birth plan, transport and phone "
        "numbers ready, and keep noticing your baby's movements until the birth.",
        "ساتواں معائنہ",
        "عالمی ادارۂ صحت کے شیڈول میں ساتواں معائنہ 38 ہفتوں پر ہے۔ پیدائش کا منصوبہ، سواری اور فون نمبر تیار رکھیں، اور پیدائش "
        "تک بچے کی حرکت پر دھیان دیتی رہیں۔",
        WHO_ANC_CONTACTS,
    ),
    (
        STAGE_PREGNANCY,
        40,
        "Your due date",
        "WHO's schedule places the eighth antenatal contact at 40 weeks. Only some babies are born on their due "
        "date. If your baby has not arrived, keep your contacts: your care team will talk with you about what "
        "happens next.",
        "پیدائش کی متوقع تاریخ",
        "عالمی ادارۂ صحت کے شیڈول میں آٹھواں معائنہ 40 ہفتوں پر ہے۔ کم ہی بچے ٹھیک متوقع تاریخ پر پیدا ہوتے ہیں۔ اگر بچہ ابھی "
        "نہیں آیا تو معائنے جاری رکھیں: آپ کی نگہداشت ٹیم آپ سے آگے کے بارے میں بات کرے گی۔",
        WHO_ANC_CONTACTS,
    ),
    (
        STAGE_POSTNATAL,
        1,
        "The first week after the birth",
        "WHO recommends at least four postnatal contacts: within 24 hours of the birth, between 48 and 72 hours, "
        "between days 7 and 14, and at six weeks. Go to the hospital at once if you have heavy bleeding, fits, a "
        "severe headache with blurred vision, chest pain or difficulty breathing, or if your baby is not feeding "
        "well, has fits or breathes fast.",
        "پیدائش کے بعد پہلا ہفتہ",
        "عالمی ادارۂ صحت کم از کم چار بعد از پیدائش معائنوں کی سفارش کرتا ہے: پیدائش کے 24 گھنٹوں کے اندر، 48 سے 72 گھنٹوں کے "
        "درمیان، 7 سے 14 دن کے درمیان، اور چھ ہفتوں پر۔ اگر بہت زیادہ خون آئے، دورہ پڑے، دھندلی نظر کے ساتھ شدید سر درد ہو، "
        "سینے میں درد یا سانس میں دشواری ہو، یا بچہ ٹھیک سے دودھ نہ پیے، اسے دورہ پڑے یا اس کی سانس تیز ہو تو فوراً ہسپتال جائیں۔",
        WHO_PNC_2022,
    ),
    (
        STAGE_POSTNATAL,
        2,
        "Feeding your baby",
        "WHO recommends giving your baby only breast milk for the first six months, starting within the first hour "
        "after the birth. Feed whenever your baby wants. Ask your care team for help if feeding hurts or your baby "
        "does not seem to get enough.",
        "بچے کو دودھ پلانا",
        "عالمی ادارۂ صحت سفارش کرتا ہے کہ پہلے چھ ماہ بچے کو صرف ماں کا دودھ پلائیں، اور پیدائش کے پہلے گھنٹے میں شروع کریں۔ جب "
        "بھی بچہ چاہے دودھ پلائیں۔ اگر دودھ پلانے میں تکلیف ہو یا لگے کہ بچے کو پورا دودھ نہیں مل رہا تو اپنی نگہداشت ٹیم سے مدد "
        "لیں۔",
        WHO_PNC_FEEDING,
    ),
    (
        STAGE_POSTNATAL,
        3,
        "How you are feeling",
        "Many mothers feel tearful or low in the first days after the birth; this usually passes within two weeks. "
        "If low mood lasts longer, or you have thoughts of harming yourself, tell your care team straight away.",
        "آپ کیسا محسوس کر رہی ہیں",
        "بہت سی مائیں پیدائش کے بعد پہلے دنوں میں رونے یا اداسی کا احساس کرتی ہیں؛ یہ عموماً دو ہفتوں میں ختم ہو جاتا ہے۔ اگر اداسی "
        "اس سے زیادہ رہے، یا خود کو نقصان پہنچانے کے خیالات آئیں، تو فوراً اپنی نگہداشت ٹیم کو بتائیں۔",
        NHS_POSTNATAL_MOOD,
    ),
    (
        STAGE_POSTNATAL,
        6,
        "Your six-week contact",
        "WHO recommends a postnatal contact six weeks after the birth. It is a good time to talk with your care team "
        "about family planning, and about how you and your baby are doing.",
        "چھ ہفتے کا معائنہ",
        "عالمی ادارۂ صحت پیدائش کے چھ ہفتے بعد ایک معائنے کی سفارش کرتا ہے۔ یہ اپنی نگہداشت ٹیم سے خاندانی منصوبہ بندی اور آپ "
        "اور بچے کی صحت کے بارے میں بات کرنے کا اچھا وقت ہے۔",
        WHO_PNC_SIX_WEEKS,
    ),
]
