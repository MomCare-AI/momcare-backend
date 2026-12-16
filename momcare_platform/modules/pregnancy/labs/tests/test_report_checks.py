"""Checks on an uploaded lab report (10 Dec 2026).

1. At upload, from her app or by staff: a photo too small, dark, blank or blurry
   is refused at once ("take it again") and nothing is stored.
2. After OCR, before anyone reviews it: a report that could not be read, shows
   no test result, or confidently names someone else is sent back with a reason
   and the uploader is asked for a new one. Nothing from it is ever stored, and
   her care team is not called to a report that was already sent back.
"""

import json

import pytest

from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.ocr.engine import FakeOCREngine
from momcare_platform.core.media.quality import measure
from momcare_platform.core.media.tests.fixtures import consent
from momcare_platform.core.media.tests.helpers import png_bytes, report_photo_bytes, upload
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.labs import checks
from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview

pytestmark = pytest.mark.django_db

MY_DOCS = "/api/my-documents/"
REVIEWS = "/api/lab-reviews/"

REPORT = """
City Diagnostic Lab
Patient Name: {name}
Sample Collected: 01/12/2026
Haemoglobin | 9.4 | g/dL | 11.5 - 15.5
Serum Ferritin | 11 | ng/mL | 13 - 150
"""


def ocr_reads(settings, text):
    settings.MOMCARE_FAKE_OCR_TEXT = text


def her_upload(client, w, data=None):
    consent(w.patient)
    return client.post(
        MY_DOCS, data={"file": upload(data if data is not None else report_photo_bytes())}, **w.mother_auth
    )


def staff_upload(client, w, data=None):
    consent(w.patient)
    return client.post(
        REVIEWS,
        data={"file": upload(data if data is not None else report_photo_bytes()), "patient": str(w.patient.pk)},
        **w.provider_auth,
    )


def care_team_told(review) -> bool:
    return Notification.objects.filter(
        notification_type=Notification.TYPE_LAB_REVIEW_PENDING, related_object_id=review.pk
    ).exists()


def sent_back_to(user, review) -> bool:
    return Notification.objects.filter(
        recipient=user, notification_type=Notification.TYPE_LAB_REVIEW_REJECTED, related_object_id=review.pk
    ).exists()


# ── 1. The photo, at upload ───────────────────────────────────────────────────


BAD_PHOTOS = {
    "photo_blurry": lambda: report_photo_bytes(blur=6),
    "photo_too_dark": lambda: report_photo_bytes(brightness=0.12),
    "photo_too_small": lambda: report_photo_bytes(size=(300, 380)),
    "photo_blank": lambda: png_bytes(size=(900, 1200), text=""),
}


@pytest.mark.parametrize("code", sorted(BAD_PHOTOS))
@pytest.mark.parametrize("who", ["her", "staff"])
def test_an_unreadable_photo_is_refused_at_once_and_nothing_is_stored(client, world, settings, code, who):
    ocr_reads(settings, REPORT.format(name="Ayesha Khan"))
    send = her_upload if who == "her" else staff_upload
    response = send(client, world, BAD_PHOTOS[code]())
    assert response.status_code == 400, response.content
    body = response.json()
    assert body["code"] == code
    assert "again" in body["file"][0] or "Take" in body["file"][0]
    assert not MediaAsset.objects.filter(category=MediaAsset.CATEGORY_LAB_REPORT).exists()
    assert not LabReview.objects.exists()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_a_clear_photo_is_accepted(client, world, settings, fmt):
    ocr_reads(settings, REPORT.format(name="Ayesha Khan"))
    response = her_upload(client, world, report_photo_bytes(fmt=fmt))
    assert response.status_code == 202, response.content
    assert response.json()["lab_review"]["status"] == "pending"


def test_the_sharpness_limit_leaves_a_wide_margin_under_a_clear_page():
    """The calibration the limit (20) rests on, kept honest: a clear page scores
    far above it, a slightly soft one still above it, a heavily blurred one below."""
    assert measure(report_photo_bytes()).sharpness > 60
    assert measure(report_photo_bytes(blur=1)).sharpness > 30
    assert measure(report_photo_bytes(blur=6)).sharpness < 20
    # Dim but sharp is not "blurry": sharpness is divided by the photo's own contrast.
    dim = measure(report_photo_bytes(brightness=0.5))
    assert dim.sharpness > 60 and dim.mean_brightness > 40


def test_a_pdf_is_not_photo_checked(client, world, settings):
    from momcare_platform.core.media.tests.helpers import pdf_bytes  # noqa: PLC0415

    ocr_reads(settings, REPORT.format(name="Ayesha Khan"))
    consent(world.patient)
    response = client.post(
        MY_DOCS, data={"file": upload(pdf_bytes(), name="r.pdf", content_type="application/pdf")}, **world.mother_auth
    )
    assert response.status_code == 202, response.content


# ── 2. After OCR ──────────────────────────────────────────────────────────────


def test_her_report_with_someone_elses_name_is_sent_back_to_her(client, world, settings):
    ocr_reads(settings, REPORT.format(name="Sana Malik"))
    response = her_upload(client, world)
    assert response.status_code == 202, response.content
    mine = response.json()["lab_review"]
    assert mine["status"] == "rejected" and mine["upload_again"] is True
    assert mine["auto_check"] == "name_mismatch"
    assert "Sana Malik" in mine["reject_reason"] and "not your name" in mine["reject_reason"]

    review = LabReview.objects.get()
    assert review.reviewed_by is None and review.checked_at is not None
    assert sent_back_to(world.patient.user, review)
    # Her care team is not sent to a report that was already sent back, and it is
    # not in their queue.
    assert not care_team_told(review)
    assert client.get(f"{REVIEWS}?status=pending", **world.nurse_auth).json()["count"] == 0
    assert not LabResult.objects.exists()
    # Her documents list says the same.
    listed = client.get(MY_DOCS, **world.mother_auth).json()["results"][0]["lab_review"]
    assert listed["upload_again"] is True and listed["auto_check"] == "name_mismatch"


def test_staff_upload_with_someone_elses_name_is_sent_back_to_the_uploader(client, world, settings):
    ocr_reads(settings, REPORT.format(name="Sana Malik"))
    response = staff_upload(client, world)
    assert response.status_code == 202, response.content
    body = response.json()
    assert body["status"] == "rejected" and body["auto_check"] == "name_mismatch"
    assert body["name_check"] == "mismatch" and body["name_on_report"] == "Sana Malik"
    assert "does not match Ayesha Khan" in body["reject_reason"]
    review = LabReview.objects.get()
    assert sent_back_to(review.uploaded_by, review)
    # Nothing reached her record, so she is not told anything.
    assert not sent_back_to(world.patient.user, review)
    # A review the checks closed cannot be verified.
    verify = client.post(
        f"{REVIEWS}{review.pk}/verify/", data="{}", content_type="application/json", **world.provider_auth
    )
    assert verify.status_code == 409


@pytest.mark.parametrize(
    "printed",
    [
        "Ayesha Khan",
        "AYESHA KHAN",
        "Mrs. Ayesha Bilal",  # her married name: one word in common is enough
        "Aysha Khan",  # an OCR slip in one letter
        "Khan Ayesha",
    ],
)
def test_her_own_name_as_printed_passes(client, world, settings, printed):
    ocr_reads(settings, REPORT.format(name=printed))
    response = her_upload(client, world)
    assert response.json()["lab_review"]["status"] == "pending"
    review = LabReview.objects.get()
    assert review.auto_check == "" and review.checked_at is not None
    assert care_team_told(review)
    detail = client.get(f"{REVIEWS}{review.pk}/", **world.provider_auth).json()
    assert detail["name_check"] == "match"


def test_no_name_on_the_report_goes_to_the_clinician_flagged(client, world, settings):
    ocr_reads(settings, REPORT.replace("Patient Name: {name}\n", ""))
    response = her_upload(client, world)
    assert response.json()["lab_review"]["status"] == "pending"
    review = LabReview.objects.get()
    assert care_team_told(review)
    detail = client.get(f"{REVIEWS}{review.pk}/", **world.provider_auth).json()
    assert detail["name_check"] == "not_found" and detail["name_on_report"] is None


def test_a_name_read_without_confidence_is_never_a_refusal(client, world, settings):
    settings.MOMCARE_REPORT_NAME_CHECK_MIN_CONFIDENCE = 0.95  # the fake engine reads at 0.9
    ocr_reads(settings, REPORT.format(name="Sana Malik"))
    response = her_upload(client, world)
    assert response.json()["lab_review"]["status"] == "pending"
    review = LabReview.objects.get()
    detail = client.get(f"{REVIEWS}{review.pk}/", **world.provider_auth).json()
    assert detail["name_check"] == "unclear"


def test_a_report_with_no_test_results_is_sent_back(client, world, settings):
    ocr_reads(settings, "City Diagnostic Lab\nPatient Name: Ayesha Khan\nThank you for visiting\n")
    mine = her_upload(client, world).json()["lab_review"]
    assert mine["status"] == "rejected" and mine["auto_check"] == "no_results"
    assert "test results" in mine["reject_reason"]


def test_a_photo_with_no_text_is_sent_back(client, world, settings):
    ocr_reads(settings, "")
    mine = her_upload(client, world).json()["lab_review"]
    assert mine["status"] == "rejected" and mine["auto_check"] == "unreadable"


def test_an_ocr_failure_that_is_not_her_photos_fault_stays_with_the_clinician(client, world, settings, monkeypatch):
    def broken(self, pages, *, hint):
        raise RuntimeError("engine crashed")

    monkeypatch.setattr(FakeOCREngine, "read", broken)
    mine = her_upload(client, world).json()["lab_review"]
    assert mine["status"] == "pending"
    review = LabReview.objects.get()
    extraction = review.extraction
    assert extraction is not None and extraction.status == DocumentExtraction.STATUS_FAILED
    assert extraction.error_code == "ocr_error"
    assert review.auto_check == "" and care_team_told(review)


def test_on_a_worker_the_checks_run_when_the_reading_finishes(client, world, settings, monkeypatch):
    """With a broker the OCR job runs later on the OCR worker: the review waits,
    unchecked and unannounced, until the job's extraction_finished signal."""
    from momcare_platform.core.media import services as media_services  # noqa: PLC0415

    monkeypatch.setattr(media_services, "enqueue", lambda *args, **kwargs: None)
    ocr_reads(settings, REPORT.format(name="Sana Malik"))
    assert her_upload(client, world).json()["lab_review"]["status"] == "pending"
    review = LabReview.objects.get()
    assert review.checked_at is None and not care_team_told(review)

    assert review.extraction is not None
    media_services.run_extraction(review.extraction)  # what the worker does
    review.refresh_from_db()
    assert review.status == "rejected" and review.auto_check == "name_mismatch"
    assert sent_back_to(world.patient.user, review)

    # A redelivered job or a second call changes nothing and tells nobody twice.
    checks.apply_checks(review)
    assert Notification.objects.filter(related_object_id=review.pk).count() == 1


def test_a_clinicians_rejection_still_reads_as_hers(client, world, settings):
    ocr_reads(settings, REPORT.format(name="Ayesha Khan"))
    her_upload(client, world)
    review = LabReview.objects.get()
    client.post(
        f"{REVIEWS}{review.pk}/reject/",
        data=json.dumps({"reason": "Please send the full page."}),
        content_type="application/json",
        **world.provider_auth,
    )
    listed = client.get(MY_DOCS, **world.mother_auth).json()["results"][0]["lab_review"]
    assert listed["status"] == "rejected" and listed["auto_check"] == "" and listed["upload_again"] is True


# ── The name comparison itself ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("hers", "printed", "expected"),
    [
        ("Fatima Noor", "FATIMA BILAL", True),
        ("Fatima Noor", "Fatma Noor", True),
        ("Fatima Noor", "Mrs. Sana Malik", False),
        ("Rukhsana Bibi", "Ayesha Bibi", False),  # "Bibi" is not a name
        ("Fatima Noor", "W/O Bilal Ahmed", False),
        ("Fatima Noor", "Mrs.", None),  # nothing to compare
        ("Fatima Noor", "Nor", False),  # 3 letters: no near match
    ],
)
def test_names_share_a_word(hers, printed, expected):
    assert checks.names_share_a_word(hers, printed) is expected


def test_review_batch41_another_womans_report_filed_by_staff_is_not_hers_to_open(client, world, settings):
    """A nurse files Sana's report under Ayesha: the check sends it back, and
    Ayesha's documents never list it (before, she could open Sana's report)."""
    ocr_reads(settings, REPORT.format(name="Sana Malik"))
    assert staff_upload(client, world).status_code == 202
    review = LabReview.objects.get()
    assert review.auto_check == "name_mismatch"

    assert client.get(MY_DOCS, **world.mother_auth).json()["count"] == 0
    asset = MediaAsset.objects.get(pk=review.document_id)
    assert asset.is_deleted and asset.blob_removed_at is not None
    assert not asset.extractions.exclude(lines=[]).exists()
    link = client.get(f"{MY_DOCS}{asset.pk}/file-link/", **world.mother_auth)
    assert link.status_code == 404
