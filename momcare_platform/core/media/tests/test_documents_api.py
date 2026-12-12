"""Documents and pre-fill extraction over the API (Phase 6).

What matters most here is what can NOT happen: another hospital reaching a
document (404, never 403), a link that outlives five minutes, a document
stored without her consent, a pre-fill upload that outlives its Save.
"""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core import signing
from django.core.management import call_command
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.ocr import engine as engine_module
from momcare_platform.core.media.tests.fixtures import consent
from momcare_platform.core.media.tests.helpers import pdf_bytes, png_bytes, upload
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.consents import has_consent
from momcare_platform.core.patients.models import CONSENT_DOCUMENT_STORAGE, Patient

pytestmark = pytest.mark.django_db

DOCS = "/api/documents/"
EXTRACT = "/api/document-extractions/"
MY_EXTRACT = "/api/my-profile/extractions/"


def post_document(client, w, headers=None, **extra):
    data = {"file": upload(png_bytes()), "patient": str(w.patient.pk), "category": "other", **extra}
    return client.post(DOCS, data=data, **(headers or w.provider_auth))


def stored_document(client, w):
    consent(w.patient)
    response = post_document(client, w)
    assert response.status_code == 201, response.content
    return response.json()["id"]


# ── Storing a document ────────────────────────────────────────────────────────


def test_storing_needs_her_document_storage_consent(client, world):
    response = post_document(client, world)
    assert response.status_code == 409
    assert response.json()["code"] == "consent_required"
    assert not MediaAsset.objects.exists()

    consent(world.patient)
    response = post_document(client, world, description="Booking visit scan")
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["mime_type"] == "image/png" and body["attached"] is True
    assert body["patient_id"] == str(world.patient.pk)
    assert len(body["sha256"]) == 64
    assert "url" not in body and "file" not in body  # only through a signed link


def test_a_withdrawn_consent_stops_new_documents(client, world):
    consent(world.patient)
    consent(world.patient, granted=False)
    assert post_document(client, world).status_code == 409


def test_a_bad_file_is_a_400_with_a_reason(client, world):
    consent(world.patient)
    response = client.post(
        DOCS,
        data={
            "file": upload(b"<svg onload=alert(1)>", name="x.png"),
            "patient": str(world.patient.pk),
            "category": "other",
        },
        **world.provider_auth,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "unsupported_type"


def test_another_hospitals_patient_is_not_found(client, world):
    consent(world.other_patient)
    response = post_document(client, world, patient=str(world.other_patient.pk))
    assert response.status_code == 404


def test_list_get_and_other_hospital_404(client, world):
    asset_id = stored_document(client, world)
    listed = client.get(f"{DOCS}?patient={world.patient.pk}", **world.nurse_auth)
    assert listed.status_code == 200
    assert [d["id"] for d in listed.json()["results"]] == [asset_id]
    assert client.get(f"{DOCS}{asset_id}/", **world.nurse_auth).status_code == 200

    # Hospital B: not in its list, and 404 (not 403) by id, for every route.
    assert client.get(DOCS, **world.other_auth).json()["count"] == 0
    for url in (f"{DOCS}{asset_id}/", f"{DOCS}{asset_id}/file-link/"):
        assert client.get(url, **world.other_auth).status_code == 404
    assert client.delete(f"{DOCS}{asset_id}/", **world.other_auth).status_code == 404
    # Her app is not hospital staff.
    assert client.get(DOCS, **world.mother_auth).status_code == 403


# ── Signed links ──────────────────────────────────────────────────────────────


def test_file_link_downloads_for_five_minutes_and_is_audited(client, world):
    asset_id = stored_document(client, world)
    link = client.get(f"{DOCS}{asset_id}/file-link/", **world.provider_auth).json()
    assert link["expires_in"] == 300
    path = link["url"].replace("http://testserver", "")

    response = client.get(path)  # no Authorization header: the token is the credential
    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    assert b"".join(response.streaming_content).startswith(b"\x89PNG")

    with bypass_rls():
        rows = AuditLog.objects.filter(resource="media-asset", resource_id=asset_id)
        assert rows.count() == 2  # minted, downloaded
        assert set(rows.values_list("user__email", flat=True)) == {"provider@docs.test"}

    # Six minutes later the same link is dead.
    later = timezone.now().timestamp() + 6 * 60
    with patch("django.core.signing.time.time", return_value=later):
        assert client.get(path).status_code == 404


def test_download_refuses_missing_forged_and_swapped_tokens(client, world):
    first = stored_document(client, world)
    second = post_document(client, world).json()["id"]
    base = f"/media/documents/{first}/"
    assert client.get(base).status_code == 401
    assert client.get(base + "?token=forged").status_code == 404
    other_token = client.get(f"{DOCS}{second}/file-link/", **world.provider_auth).json()["url"].split("token=")[1]
    assert client.get(base + "?token=" + other_token).status_code == 404
    # A token minted with Phase 1's private-file salt is not a document token.
    assert client.get(base + "?token=" + signing.dumps({"a": first}, salt="momcare.private-file")).status_code == 404


def test_a_deleted_document_stops_downloading_at_once(client, world):
    asset_id = stored_document(client, world)
    path = client.get(f"{DOCS}{asset_id}/file-link/", **world.provider_auth).json()["url"]
    assert client.delete(f"{DOCS}{asset_id}/", **world.provider_auth).status_code == 204
    assert client.get(path.replace("http://testserver", "")).status_code == 404
    assert client.get(f"{DOCS}{asset_id}/", **world.provider_auth).status_code == 404
    with bypass_rls():
        asset = MediaAsset.objects.get(pk=asset_id)
    # Soft: the row stays, the bytes stay until the grace period ends.
    assert asset.is_deleted and asset.blob_removed_at is None
    assert asset.file.storage.exists(str(asset.file.name))


def test_cleanup_purges_bytes_after_grace_and_expired_unattached_uploads(
    client, world, django_capture_on_commit_callbacks
):
    asset_id = stored_document(client, world)
    client.delete(f"{DOCS}{asset_id}/", **world.provider_auth)
    prefill = client.post(EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.provider_auth)
    prefill_id = prefill.json()["document"]["id"]
    with bypass_rls():
        MediaAsset.objects.filter(pk=asset_id).update(deleted_at=timezone.now() - timedelta(days=31))
        MediaAsset.objects.filter(pk=prefill_id).update(expires_at=timezone.now() - timedelta(minutes=1))
        names = {a.pk: a.file.name for a in MediaAsset.objects.all()}
    with django_capture_on_commit_callbacks(execute=True):
        call_command("cleanup_media")
    with bypass_rls():
        purged = MediaAsset.objects.get(pk=asset_id)
        expired = MediaAsset.objects.get(pk=prefill_id)
        assert purged.blob_removed_at is not None
        assert expired.is_deleted and expired.deleted_reason == MediaAsset.DELETED_EXPIRED
        assert not purged.file.storage.exists(str(names[purged.pk]))
        assert not expired.file.storage.exists(str(names[expired.pk]))
        # What OCR read from the expired upload goes with it.
        assert DocumentExtraction.objects.get(asset=expired).fields == {}


def test_local_documents_are_outside_media_root(client, world, settings):
    asset_id = stored_document(client, world)
    with bypass_rls():
        asset = MediaAsset.objects.get(pk=asset_id)
    path = asset.file.path
    assert path.startswith(settings.MOMCARE_PRIVATE_MEDIA_ROOT)
    assert not path.startswith(settings.MEDIA_ROOT + "/documents")
    # And the storage key carries no name or other personal data.
    assert "Ayesha" not in str(asset.file.name) and asset.pk.hex in str(asset.file.name)


# ── Onboarding pre-fill (web) ─────────────────────────────────────────────────


def test_prefill_upload_returns_202_and_fields_for_the_form(client, world, settings):
    settings.MOMCARE_FAKE_OCR_TEXT = "Name: Sana Ali\nCNIC: 61101-7654321-0\nDate of Birth: 03/02/1998"
    response = client.post(
        EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.provider_auth
    )
    assert response.status_code == 202, response.content
    job = response.json()["extraction"]
    assert job["engine"] == "fake"  # never passes for a real reading
    polled = client.get(f"{EXTRACT}{job['id']}/", **world.provider_auth)
    assert polled.status_code == 200
    body = polled.json()
    assert body["status"] == "ready" and body["poll_after_ms"] is None
    assert {k: v["value"] for k, v in body["fields"].items()} == {
        "first_name": "Sana",
        "last_name": "Ali",
        "national_id": "61101-7654321-0",
        "date_of_birth": "1998-02-03",
    }
    # Not saved anywhere: no patient exists with that ID.
    assert not Patient.objects.filter(national_id="61101-7654321-0").exists()
    # Another hospital cannot poll it.
    assert client.get(f"{EXTRACT}{job['id']}/", **world.other_auth).status_code == 404


def test_prefill_accepts_a_pdf_rendered_to_pages(client, world):
    response = client.post(
        EXTRACT,
        data={
            "file": upload(pdf_bytes(pages=2), name="anc.pdf", content_type="application/pdf"),
            "purpose": "pregnancy_record",
        },
        **world.provider_auth,
    )
    assert response.status_code == 202
    job = response.json()["extraction"]
    assert job["status"] == "ready"
    assert job["fields"]["pregnancy.edd_source"]["value"] == "ultrasound"


def test_prefill_refuses_lab_report_purpose(client, world):
    response = client.post(EXTRACT, data={"file": upload(png_bytes()), "purpose": "lab_report"}, **world.provider_auth)
    assert response.status_code == 400


def onboarding_body(**extra):
    return {
        "first_name": "Sana",
        "last_name": "Ali",
        "date_of_birth": "1998-02-03",
        "address_line1": "House 3, Street 9",
        "address_line2": "G-9/2",
        "city": "Islamabad",
        "postal_code": "44000",
        "country": "Pakistan",
        "state": "Islamabad Capital Territory",
        # Phase 7: strict onboarding needs one emergency contact.
        "emergency_contacts": [{"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321"}],
        **extra,
    }


def _prefill_id(client, w, purpose="id_document"):
    response = client.post(EXTRACT, data={"file": upload(png_bytes()), "purpose": purpose}, **w.provider_auth)
    return response.json()["document"]["id"]


def test_onboarding_save_with_consent_attaches_the_documents(client, world):
    id_doc, record = _prefill_id(client, world), _prefill_id(client, world, "pregnancy_record")
    response = client.post(
        "/api/patients/",
        data=json.dumps(onboarding_body(documents=[id_doc, record], document_storage_consent=True)),
        content_type="application/json",
        **world.provider_auth,
    )
    assert response.status_code == 201, response.content
    assert sorted(response.json()["documents"]["kept"]) == sorted([id_doc, record])
    patient = Patient.objects.get(pk=response.json()["id"])
    assert has_consent(patient, CONSENT_DOCUMENT_STORAGE)
    listed = client.get(f"{DOCS}?patient={patient.pk}", **world.provider_auth).json()
    assert {d["id"] for d in listed["results"]} == {id_doc, record}
    assert all(d["attached"] and d["expires_at"] is None for d in listed["results"])


def test_onboarding_save_without_consent_removes_the_file_at_once(client, world, django_capture_on_commit_callbacks):
    id_doc = _prefill_id(client, world)
    with bypass_rls():
        name = MediaAsset.objects.get(pk=id_doc).file.name
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            "/api/patients/",
            data=json.dumps(onboarding_body(documents=[id_doc])),
            content_type="application/json",
            **world.provider_auth,
        )
    assert response.status_code == 201, response.content
    assert response.json()["documents"] == {"kept": [], "removed": [id_doc]}
    with bypass_rls():
        asset = MediaAsset.objects.get(pk=id_doc)
        assert asset.is_deleted and asset.deleted_reason == MediaAsset.DELETED_NO_CONSENT
        assert not asset.file.storage.exists(str(name))
        assert DocumentExtraction.objects.get(asset=asset).fields == {}


def test_onboarding_cannot_attach_another_hospitals_upload(client, world, auth):
    theirs = client.post(EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.other_auth)
    response = client.post(
        "/api/patients/",
        data=json.dumps(onboarding_body(documents=[theirs.json()["document"]["id"]], document_storage_consent=True)),
        content_type="application/json",
        **world.provider_auth,
    )
    assert response.status_code == 400
    assert "documents" in response.json()
    assert not Patient.objects.filter(first_name="Sana", last_name="Ali").exists()


# ── Her own ID pre-fill (app) ─────────────────────────────────────────────────


def my_prefill(client, headers):
    response = client.post(MY_EXTRACT, data={"file": upload(png_bytes())}, **headers)
    assert response.status_code == 202, response.content
    return response.json()


def test_her_id_prefill_is_hers_alone(client, world, settings):
    settings.MOMCARE_FAKE_OCR_TEXT = "Name: Ayesha Khan\nCNIC: 35202-1234567-1"
    job = my_prefill(client, world.mother_auth)["extraction"]
    mine = client.get(f"{MY_EXTRACT}{job['id']}/", **world.mother_auth)
    assert mine.status_code == 200
    assert mine.json()["fields"]["national_id"]["value"] == "35202-1234567-1"
    # Another woman, and her own hospital's staff, cannot read it.
    assert client.get(f"{MY_EXTRACT}{job['id']}/", **world.other_mother_auth).status_code == 404
    assert client.get(f"{EXTRACT}{job['id']}/", **world.provider_auth).status_code == 404
    with bypass_rls():
        assert MediaAsset.objects.get(pk=job["document_id"]).organization_id is None


def test_her_profile_save_keeps_the_id_only_with_consent(client, world):
    first = my_prefill(client, world.mother_auth)["document"]["id"]
    saved = client.patch(
        "/api/my-profile/",
        data=json.dumps({"id_document": first}),
        content_type="application/json",
        **world.mother_auth,
    )
    assert saved.status_code == 200, saved.content
    assert saved.json()["id_document"] == {"kept": [], "removed": [first]}

    consent(world.patient)
    second = my_prefill(client, world.mother_auth)["document"]["id"]
    saved = client.patch(
        "/api/my-profile/",
        data=json.dumps({"id_document": second}),
        content_type="application/json",
        **world.mother_auth,
    )
    assert saved.json()["id_document"] == {"kept": [second], "removed": []}
    mine = client.get("/api/my-documents/", **world.mother_auth).json()
    assert [d["id"] for d in mine["results"]] == [second]


def test_her_profile_cannot_claim_someone_elses_upload(client, world):
    theirs = my_prefill(client, world.other_mother_auth)["document"]["id"]
    saved = client.patch(
        "/api/my-profile/",
        data=json.dumps({"id_document": theirs}),
        content_type="application/json",
        **world.mother_auth,
    )
    assert saved.status_code == 400
    with bypass_rls():
        assert MediaAsset.objects.get(pk=theirs).attached_at is None


# ── Engine failures and the queue ─────────────────────────────────────────────


def test_an_unavailable_engine_fails_the_job_not_the_request(client, world, settings):
    settings.MOMCARE_OCR_ENGINE = "easyocr"
    with patch.object(engine_module.EasyOCREngine, "_get_reader", side_effect=engine_module.EngineUnavailable("x")):
        response = client.post(
            EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.provider_auth
        )
    assert response.status_code == 202
    job = response.json()["extraction"]
    assert (job["status"], job["error_code"]) == ("failed", "ocr_unavailable")
    assert job["fields"] == {}


def test_with_a_broker_the_job_goes_to_the_ocr_queue_after_commit(
    client, world, settings, django_capture_on_commit_callbacks
):
    from momcare_platform.core.media.tasks import run_extraction_task

    settings.BACKGROUND_JOBS_ENABLED = True
    sent = []
    with (
        patch.object(run_extraction_task, "apply_async", side_effect=lambda **kw: sent.append(kw)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(
            EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.provider_auth
        )
    assert response.status_code == 202
    assert response.json()["extraction"]["status"] == "queued"
    assert len(sent) == 1
    from django.conf import settings as live

    assert live.CELERY_TASK_ROUTES["ocr.*"] == {"queue": "ocr"}
    assert run_extraction_task.name == "ocr.run_extraction"

    # The worker form: loads the job by id under bypass_rls and finishes it.
    run_extraction_task(sent[0]["args"][0])
    with bypass_rls():
        assert DocumentExtraction.objects.get(pk=sent[0]["args"][0]).status == "ready"


def test_uploads_are_throttled_per_user_but_reading_is_not(client, world):
    from momcare_platform.core.media.api.views import DocumentUploadThrottle

    consent(world.patient)
    with patch.object(DocumentUploadThrottle, "get_rate", return_value="2/hour"):
        assert post_document(client, world).status_code == 201
        assert post_document(client, world).status_code == 201
        assert post_document(client, world).status_code == 429
        assert client.get(DOCS, **world.provider_auth).status_code == 200
        # Another user has their own budget.
        assert post_document(client, world, headers=world.nurse_auth).status_code == 201


@pytest.mark.parametrize("category", ["content_audio", "bulk_import", "invoice", "compliance_export", "report_export"])
def test_a_server_only_category_is_refused_for_a_patient_document(client, world, category):
    """A patient document filed as content audio was downloaded with no access
    audit row (12 Dec 2026): staff may file only the four patient kinds."""
    consent(world.patient)
    response = post_document(client, world, category=category)
    assert response.status_code == 400, response.content
    assert "category" in response.json()
    assert not MediaAsset.objects.filter(category=category).exists()


def test_a_forged_forwarded_address_never_breaks_a_download(client, world):
    """X-Forwarded-For: junk failed the access-audit insert: a 500 on download."""
    asset_id = stored_document(client, world)
    path = client.get(f"{DOCS}{asset_id}/file-link/", **world.provider_auth).json()["url"]
    response = client.get(path.replace("http://testserver", ""), HTTP_X_FORWARDED_FOR="junk")
    assert response.status_code == 200
    b"".join(response.streaming_content)


def test_a_huge_pdf_page_renders_no_larger_than_an_accepted_photo():
    """A 200-inch square page rendered to ~40,000 px a side in the web worker."""
    from momcare_platform.core.media.services import PDF_RENDER_DPI, _render_scale  # noqa: PLC0415
    from momcare_platform.core.media.validation import MAX_IMAGE_PIXELS  # noqa: PLC0415

    scale = _render_scale(14400, 14400)
    assert (14400 * scale) * (14400 * scale) <= MAX_IMAGE_PIXELS * 1.0001
    assert _render_scale(595, 842) == PDF_RENDER_DPI / 72  # an A4 page keeps the OCR resolution
