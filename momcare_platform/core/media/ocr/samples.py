"""What the fake OCR engine "reads" when a test or developer has not given it
text (``settings.MOMCARE_FAKE_OCR_TEXT``). Synthetic people, synthetic numbers.
``|`` separates segments on one row, the way EasyOCR splits table columns."""

ID_DOCUMENT = """
ISLAMIC REPUBLIC OF PAKISTAN
NATIONAL IDENTITY CARD
Name
Ayesha Khan
Father Name
Imran Khan
Gender | Country of Stay
F | Pakistan
Identity Number | Date of Birth
35202-1234567-1 | 12.04.1995
Date of Issue | Date of Expiry
01.06.2019 | 01.06.2029
Address: House 12, Street 4, F-7/2 Islamabad
Mobile: 0300-1234567
"""

PREGNANCY_RECORD = """
CITY MATERNITY HOSPITAL
Antenatal Card
Name: Ayesha Khan | Age: 30
G2 P1 | Blood Group: B Positive
LMP: 15/06/2026
EDD (by USG): 24/03/2027
Previous C-Section: No
Chronic Hypertension: No
Diabetes: No
Hb: 10.8 g/dL
"""

LAB_REPORT = """
City Diagnostic Lab
Patient Name: Ayesha Khan
Sample Collected: 20/11/2026
Test | Result | Unit | Reference Range
Haemoglobin | 10.2 | g/dL | 11.5 - 15.5
Blood Glucose (F) | 94 | mg/dL | 70 - 100
Platelet Count | 250 | x10^9/L | 150 - 400
Serum Ferritin | 18 | ng/mL | 15 - 150
"""

SAMPLES = {
    "id_document": ID_DOCUMENT,
    "pregnancy_record": PREGNANCY_RECORD,
    "lab_report": LAB_REPORT,
}
