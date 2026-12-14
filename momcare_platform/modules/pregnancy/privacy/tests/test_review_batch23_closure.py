"""Review batch 23: closing her account removes her own identity files.

Each test failed before its fix. The ID card she saved on her profile (no hospital, no
patient, never expiring) and its OCR text -- her name and national ID number
-- stayed after the closure, and so did the identity snapshot on the join
requests she sent to hospitals that never enrolled her. And an export lost
by the worker (left queued/running) answered 409 to every later request.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.tests.helpers import png_bytes
from momcare_platform.core.patients.models import PatientJoinRequest
from momcare_platform.modules.pregnancy.privacy.models import PatientDataExport
from momcare_platform.modules.pregnancy.privacy.tests.test_data_rights import (  # noqa: F401 -- fixtures
    CONSOLE,
    asked,
    people,
    post,
)

pytestmark = pytest.mark.django_db


def test_closing_removes_her_own_id_scan_its_text_and_her_sent_snapshots(client, people, asked):  # noqa: F811
    newcomer = people.newcomer
    card = media_services.store_upload(
        SimpleUploadedFile("id.png", png_bytes(), content_type="image/png"),
        category=MediaAsset.CATEGORY_ID_DOCUMENT,
        purpose=MediaAsset.PURPOSE_PREFILL,
        uploaded_by=newcomer,
        owner=newcomer,
    )
    media_services.attach(card, owner=newcomer)
    extraction = DocumentExtraction.objects.create(
        asset=card,
        owner=newcomer,
        requested_by=newcomer,
        purpose=DocumentExtraction.PURPOSE_CHOICES[0][0],
        fields={"national_id": "3520299999991", "first_name": "Nida"},
        lines=["NIDA ASLAM", "3520299999991"],
    )
    refused = PatientJoinRequest.objects.create(
        user=newcomer,
        organization=people.b.org,
        status=PatientJoinRequest.STATUS_REJECTED,
        draft={"first_name": "Nida", "national_id": "3520299999991"},
    )

    response = post(client, f"{CONSOLE}{asked.nobodys.pk}/complete/", people.root_auth)
    assert response.status_code == 200, response.content

    card.refresh_from_db()
    extraction.refresh_from_db()
    refused.refresh_from_db()
    assert card.is_deleted and card.blob_removed_at is not None
    assert extraction.fields == {} and extraction.lines == []
    assert refused.draft == {}


def test_a_document_on_a_hospital_record_stays(client, people, asked):  # noqa: F811
    mother = people.mother
    record_doc = media_services.store_upload(
        SimpleUploadedFile("lab.png", png_bytes(), content_type="image/png"),
        category=MediaAsset.CATEGORY_ID_DOCUMENT,
        purpose=MediaAsset.PURPOSE_RECORD,
        uploaded_by=mother.user,
        owner=mother.user,
        organization=people.a.org,
        patient=mother,
        attached=True,
    )
    response = post(client, f"/api/account-closures/{asked.mine.pk}/complete/", people.admin_auth)
    assert response.status_code == 200, response.content
    record_doc.refresh_from_db()
    assert not record_doc.is_deleted


def test_a_lost_export_does_not_block_her_for_good(client, people):  # noqa: F811
    stuck = PatientDataExport.objects.create(user=people.mother.user, status=PatientDataExport.STATUS_RUNNING)
    PatientDataExport.objects.filter(pk=stuck.pk).update(created_at=timezone.now() - timedelta(hours=1))

    response = post(client, "/api/my-data-export/", people.mother_auth)
    assert response.status_code == 202, response.content
    stuck.refresh_from_db()
    assert stuck.status == PatientDataExport.STATUS_FAILED and stuck.error


def test_a_fresh_export_still_counts_as_in_progress(client, people):  # noqa: F811
    PatientDataExport.objects.create(user=people.mother.user, status=PatientDataExport.STATUS_RUNNING)
    response = post(client, "/api/my-data-export/", people.mother_auth)
    assert response.status_code == 409 and response.json()["code"] == "export_in_progress"
