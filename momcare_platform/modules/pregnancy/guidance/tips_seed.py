"""The first set of weekly pregnancy tips (MC-036/011), loaded by a data migration.

Small on purpose: one or two per stage of pregnancy, each a short paraphrase of
a named public source (WHO or the NHS), with its link. No numbers beyond what
the source itself states. The Urdu text is our own translation and has not been
reviewed by a clinician or a professional translator; the content as a whole
has not been reviewed by an obstetrician.

Kept in a module (not inline in the migration) so the tests and the design doc
read the same list the migration loads.
"""

WHO_ANC_2016 = (
    "WHO recommendations on antenatal care for a positive pregnancy experience (2016)",
    "https://www.who.int/publications/i/item/9789241549912",
)
WHO_PCPNC = (
    "WHO Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for essential practice, 3rd ed. (2015), C14-C15",
    "https://www.who.int/publications/i/item/9789241549356",
)
WHO_ACTIVITY_2020 = (
    "WHO guidelines on physical activity and sedentary behaviour (2020)",
    "https://www.who.int/publications/i/item/9789240015128",
)
NHS_VITAMINS = (
    "NHS: Vitamins, supplements and nutrition in pregnancy",
    "https://www.nhs.uk/pregnancy/keeping-well/vitamins-supplements-and-nutrition/",
)
NHS_ALCOHOL = (
    "NHS: Drinking alcohol while pregnant",
    "https://www.nhs.uk/pregnancy/keeping-well/drinking-alcohol-while-pregnant/",
)
NHS_MOVEMENTS = (
    "NHS: Your baby's movements",
    "https://www.nhs.uk/pregnancy/keeping-well/your-babys-movements/",
)
NHS_STILLBIRTH = (
    "NHS: Reducing the risk of stillbirth",
    "https://www.nhs.uk/pregnancy/keeping-well/reducing-the-risk-of-stillbirth/",
)
NHS_LABOUR = (
    "NHS: Signs that labour has begun",
    "https://www.nhs.uk/pregnancy/labour-and-birth/signs-of-labour/signs-that-labour-has-begun/",
)

# (week_from, week_to, order, title_en, body_en, title_ur, body_ur, source)
TIPS = [
    (
        1,
        12,
        0,
        "Book your first antenatal visit",
        "WHO advises a first antenatal contact within the first 12 weeks of pregnancy and at least eight "
        "contacts in all. Early visits find problems while there is time to act.",
        "پہلا معائنہ جلد کروائیں",
        "عالمی ادارۂ صحت کے مطابق حمل کے پہلے 12 ہفتوں میں پہلا معائنہ اور کل کم از کم آٹھ معائنے ہونے چاہئیں۔ "
        "جلد معائنے سے مسائل بروقت پکڑے جاتے ہیں۔",
        WHO_ANC_2016,
    ),
    (
        1,
        12,
        1,
        "Folic acid every day",
        "The NHS advises taking 400 micrograms of folic acid every day until you are 12 weeks pregnant. "
        "It helps prevent problems in the baby's brain and spine. Take what your doctor prescribed.",
        "روزانہ فولک ایسڈ",
        "برطانیہ کی سرکاری صحت سروس (NHS) کے مطابق حمل کے 12 ہفتے تک روزانہ 400 مائیکروگرام فولک ایسڈ لیں۔ "
        "یہ بچے کے دماغ اور ریڑھ کی ہڈی کے نقائص سے بچاتا ہے۔ وہی دوا لیں جو آپ کے ڈاکٹر نے لکھی ہے۔",
        NHS_VITAMINS,
    ),
    (
        1,
        42,
        2,
        "No alcohol, no smoking",
        "The NHS says the safest approach in pregnancy is not to drink alcohol at all. Ask your care team "
        "for help if you smoke or someone at home smokes around you.",
        "شراب اور تمباکو سے پرہیز",
        "NHS کے مطابق حمل میں سب سے محفوظ یہی ہے کہ شراب بالکل نہ پیئں۔ اگر آپ سگریٹ پیتی ہیں یا گھر میں کوئی "
        "آپ کے پاس سگریٹ پیتا ہے تو اپنی نگہداشت ٹیم سے مدد لیں۔",
        NHS_ALCOHOL,
    ),
    (
        13,
        27,
        0,
        "Iron and folic acid tablets",
        "WHO recommends a daily iron and folic acid supplement throughout pregnancy to prevent anaemia. "
        "Take the tablets your doctor prescribed and confirm each dose in the app.",
        "آئرن اور فولک ایسڈ کی گولیاں",
        "عالمی ادارۂ صحت خون کی کمی سے بچاؤ کے لیے پورے حمل میں روزانہ آئرن اور فولک ایسڈ لینے کی سفارش کرتا ہے۔ "
        "ڈاکٹر کی تجویز کردہ گولیاں لیں اور ہر خوراک ایپ میں درج کریں۔",
        WHO_ANC_2016,
    ),
    (
        13,
        36,
        1,
        "Keep moving",
        "WHO advises pregnant women without medical reasons not to, to do at least 150 minutes of "
        "moderate activity, such as brisk walking, spread across the week. Follow the exercise in your care plan.",
        "چلتی پھرتی رہیں",
        "عالمی ادارۂ صحت کے مطابق جن حاملہ خواتین کو کوئی طبی رکاوٹ نہ ہو وہ ہفتے بھر میں کم از کم 150 منٹ "
        "درمیانی ورزش کریں، جیسے تیز چلنا۔ اپنے کیئر پلان میں دی گئی ورزش پر عمل کریں۔",
        WHO_ACTIVITY_2020,
    ),
    (
        16,
        24,
        2,
        "Your baby's first movements",
        "The NHS says most women first feel their baby move between 16 and 24 weeks. If you have not felt "
        "your baby move by 24 weeks, tell your care team.",
        "بچے کی پہلی حرکت",
        "NHS کے مطابق زیادہ تر خواتین 16 سے 24 ہفتوں کے درمیان پہلی بار بچے کی حرکت محسوس کرتی ہیں۔ "
        "اگر 24 ہفتے تک حرکت محسوس نہ ہو تو اپنی نگہداشت ٹیم کو بتائیں۔",
        NHS_MOVEMENTS,
    ),
    (
        24,
        42,
        3,
        "Know the danger signs",
        "Go to the hospital immediately, day or night, if you have vaginal bleeding, fits, a severe headache "
        "with blurred vision, fever and are too weak to get out of bed, severe abdominal pain, or fast or "
        "difficult breathing. You can report these in the app too.",
        "خطرے کی علامات پہچانیں",
        "اگر خون آئے، دورہ پڑے، شدید سر درد کے ساتھ دھندلا نظر آئے، بخار ہو اور بستر سے اٹھ نہ سکیں، پیٹ میں "
        "شدید درد ہو، یا سانس تیز یا مشکل ہو تو دن ہو یا رات فوراً ہسپتال جائیں۔ آپ یہ ایپ میں بھی بتا سکتی ہیں۔",
        WHO_PCPNC,
    ),
    (
        28,
        42,
        4,
        "Go to sleep on your side",
        "From 28 weeks, the NHS advises going to sleep on your side, left or right. Going to sleep on your "
        "back increases the risk of stillbirth. If you wake up on your back, just turn onto your side.",
        "کروٹ کے بل سوئیں",
        "NHS کے مطابق 28 ہفتوں کے بعد بائیں یا دائیں کروٹ پر سونا شروع کریں۔ پیٹھ کے بل سونے سے مردہ بچے کی "
        "پیدائش کا خطرہ بڑھتا ہے۔ اگر آنکھ کھلے اور آپ پیٹھ کے بل ہوں تو بس کروٹ بدل لیں۔",
        NHS_STILLBIRTH,
    ),
    (
        28,
        42,
        5,
        "Notice your baby's movements",
        "Get to know your baby's usual pattern of movements. If you think the movements have slowed down "
        "or changed, contact your care team straight away. Do not wait until the next day.",
        "بچے کی حرکت پر دھیان دیں",
        "اپنے بچے کی حرکت کا معمول پہچانیں۔ اگر لگے کہ حرکت کم ہو گئی یا بدل گئی ہے تو فوراً اپنی نگہداشت ٹیم "
        "سے رابطہ کریں۔ اگلے دن کا انتظار نہ کریں۔",
        NHS_STILLBIRTH,
    ),
    (
        32,
        42,
        6,
        "Make a birth and emergency plan",
        "Decide now where you will give birth, how you will get there day or night, who will go with you, "
        "and how you will pay for transport and care, so nothing has to be arranged in an emergency.",
        "زچگی اور ہنگامی منصوبہ بنائیں",
        "ابھی سے طے کریں کہ زچگی کہاں ہوگی، دن یا رات وہاں کیسے پہنچیں گی، ساتھ کون جائے گا، اور سواری و "
        "علاج کے خرچ کا انتظام کیسے ہوگا، تاکہ ہنگامی حالت میں کچھ سوچنا نہ پڑے۔",
        WHO_PCPNC,
    ),
    (
        37,
        42,
        7,
        "Signs that labour has started",
        "Regular, painful contractions, your waters breaking, or a 'show' of mucus can mean labour has "
        "started. The NHS advises calling your maternity unit if your waters break or you are worried.",
        "زچگی شروع ہونے کی علامات",
        "باقاعدہ اور تکلیف دہ درد، پانی کی تھیلی پھٹنا، یا لیس دار مادہ آنا زچگی شروع ہونے کی علامت ہو سکتی ہے۔ "
        "NHS کے مطابق پانی کی تھیلی پھٹے یا آپ پریشان ہوں تو اپنے ہسپتال سے رابطہ کریں۔",
        NHS_LABOUR,
    ),
]
