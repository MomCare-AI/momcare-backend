"""Review batch 48: lab reports.

* A clinician rejecting a report STAFF filed: the decision goes to the
  uploader, never to her (she never sent it); ``wrong_patient`` removes the
  file from her record, as the automatic name check does.
* OCR finishing late on the worker never overrules a clinician already typing
  the report by hand (a saved draft).
* Her document list costs a fixed number of queries.
"""

import json

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.labs.models import LabReview
from momcare_platform.modules.pregnancy.labs.tests.test_report_checks import (
    MY_DOCS,
    REPORT,
    REVIEWS,
    care_team_told,
    her_upload,
    ocr_reads,
    sent_back_to,
    staff_upload,
)

pytestmark = pytest.mark.django_db

NO_NAME = REPORT.replace("Patient Name: {name}\n", "")


def reject(client, review, headers, **body):
    return client.post(
        f"{REVIEWS}{review.pk}/reject/", data=json.dumps(body), content_type="application/json", **headers
    )


def test_a_staff_filed_report_filed_under_the_wrong_woman_leaves_her_record(client, world, settings):
    ocr_reads(settings, NO_NAME)  # no name to compare: it reaches the clinician
    assert staff_upload(client, world).status_code == 202
    review = LabReview.objects.get()
    assert review.status == "pending"
    response = reject(client, review, world.nurse_auth, reason="This is Sana Malik's report.", wrong_patient=True)
    assert response.status_code == 200, response.content
    # Never told to her; told to the person who filed it.
    assert not sent_back_to(world.patient.user, review)
    assert sent_back_to(world.provider, review)
    # Gone from her documents.
    assert client.get(MY_DOCS, **world.mother_auth).json()["count"] == 0
    assert MediaAsset.objects.get(pk=review.document_id).is_deleted


def test_a_rejected_staff_filed_report_never_asks_her_to_upload_again(client, world, settings):
    ocr_reads(settings, NO_NAME)
    staff_upload(client, world)
    review = LabReview.objects.get()
    assert reject(client, review, world.nurse_auth, reason="Please rescan the page.").status_code == 200
    assert not Notification.objects.filter(recipient=world.patient.user, related_object_id=review.pk).exists()
    listed = client.get(MY_DOCS, **world.mother_auth).json()["results"][0]["lab_review"]
    assert listed["status"] == "rejected" and listed["upload_again"] is False


def test_late_ocr_never_overrules_a_clinicians_draft(client, world, settings, monkeypatch):
    from momcare_platform.core.media import services as media_services  # noqa: PLC0415

    monkeypatch.setattr(media_services, "enqueue", lambda *args, **kwargs: None)
    ocr_reads(settings, "City Diagnostic Lab\nPatient Name: Ayesha Khan\nThank you for visiting\n")  # no results
    her_upload(client, world)
    review = LabReview.objects.get()
    LabReview.objects.filter(pk=review.pk).update(edited_at=timezone.now(), fields={"results": []})
    assert review.extraction is not None
    media_services.run_extraction(review.extraction)  # the worker finishes
    review.refresh_from_db()
    assert review.status == "pending" and review.checked_at is not None
    assert care_team_told(review)


def test_her_document_list_costs_a_fixed_number_of_queries(client, world, settings):
    ocr_reads(settings, REPORT.format(name="Ayesha Khan"))
    her_upload(client, world)

    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(MY_DOCS, **world.mother_auth).status_code == 200
        return len(ctx.captured_queries)

    one = count()
    her_upload(client, world)
    her_upload(client, world)
    assert count() == one
