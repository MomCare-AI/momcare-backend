"""Printable antenatal card and discharge summary (Phase 18, design C9).

The PDF is built (inline without a broker), stored with no patient on the
asset, opened here with pypdfium2 to read its text, leaves only by the signed
link, and stays inside her hospital; she sees only what she asked for, and her
discharge summary only once she is discharged. Screening answers are never
printed. Plus the executive report's births and screening counts."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlparse

import pypdfium2 as pdfium
import pytest
from django.utils import timezone

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.modules.pregnancy.delivery.tests.conftest import post, record_birth
from momcare_platform.modules.pregnancy.mental_health import services as screening_services
from momcare_platform.modules.pregnancy.reports.models import PatientPrintout

pytestmark = pytest.mark.django_db


def printouts_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/printouts/"


def pdf_text(client, payload) -> str:
    link = urlparse(payload["download"]["url"])
    response = client.get(f"{link.path}?{link.query}")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf" and "attachment" in response["Content-Disposition"]
    data = b"".join(response.streaming_content)
    document = pdfium.PdfDocument(data)
    try:
        return "\n".join(document[i].get_textpage().get_text_range() for i in range(len(document)))
    finally:
        document.close()


def test_a_staff_antenatal_card_is_a_real_pdf_with_her_record(client, clinic):
    from momcare_platform.modules.pregnancy.visits.tests.test_phase16_visits import visits_url  # noqa: PLC0415

    post(
        client,
        visits_url(clinic.pregnancy),
        clinic.provider_auth,
        {"weight_kg": "61.0", "vitals": {"systolic_bp": 118, "diastolic_bp": 76}},
    )
    screening_services.record_screening(
        clinic.pregnancy, instrument="phq9", answers=[1] * 9, mode="interview", by=clinic.provider
    )
    response = post(client, printouts_url(clinic.pregnancy), clinic.nurse_auth, {"kind": "antenatal_card"})
    assert response.status_code == 202, response.content
    body = response.json()
    assert body["status"] == "ready" and body["download"]["url"] and body["language"] == "en"
    text = pdf_text(client, body)
    assert "Antenatal card" in text and clinic.patient.full_name in text and "118/76" in text
    assert "not been reviewed by an obstetrician" in text
    # Her most sensitive answers never travel on paper.
    assert "PHQ" not in text and "Little interest" not in text
    asset = MediaAsset.objects.get(category=MediaAsset.CATEGORY_CLINICAL_PRINTOUT)
    assert asset.patient_id is None and asset.expires_at is not None
    again = client.get(f"/api/printouts/{body['id']}/", **clinic.admin_auth)
    assert again.status_code == 200 and again.json()["status"] == "ready"


def test_a_discharge_summary_after_the_birth(client, clinic):
    refused = post(client, printouts_url(clinic.pregnancy), clinic.provider_auth, {"kind": "discharge_summary"})
    assert refused.status_code == 409 and refused.json()["code"] == "nothing_yet"
    record_birth(client, clinic, hours_ago=30)
    post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/visits/",
        clinic.provider_auth,
        {"kind": "pnc", "fp_counselling_done": True, "fp_method_chosen": "implant"},
    )
    post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/discharge/",
        clinic.provider_auth,
        {"reason": "postnatal_care_completed", "follow_up": "Recheck haemoglobin in 6 weeks."},
    )
    body = post(client, printouts_url(clinic.pregnancy), clinic.provider_auth, {"kind": "discharge_summary"}).json()
    text = pdf_text(client, body)
    assert "Discharge summary" in text and "Spontaneous vaginal birth" in text and "3100" in text
    assert "Recheck haemoglobin in 6 weeks." in text and "Implant" in text


def test_tenancy_and_her_own_copies(client, clinic):
    staff = post(client, printouts_url(clinic.pregnancy), clinic.provider_auth, {"kind": "antenatal_card"}).json()
    assert (
        post(
            client, printouts_url(clinic.pregnancy), clinic.other_provider_auth, {"kind": "antenatal_card"}
        ).status_code
        == 404
    )
    assert client.get(f"/api/printouts/{staff['id']}/", **clinic.other_auth).status_code == 404
    # Hers: only what she asked for herself.
    assert client.get(f"/api/my-printouts/{staff['id']}/", **clinic.mother_auth).status_code == 404
    mine = post(client, "/api/my-printouts/", clinic.mother_auth, {"kind": "antenatal_card"})
    assert mine.status_code == 202 and mine.json()["download"] is not None
    assert client.get("/api/my-printouts/", **clinic.mother_auth).json()["count"] == 1
    assert client.get(f"/api/my-printouts/{mine.json()['id']}/", **clinic.neighbour_auth).status_code == 404
    early = post(client, "/api/my-printouts/", clinic.mother_auth, {"kind": "discharge_summary"})
    assert early.status_code == 409 and early.json()["code"] == "not_discharged"
    assert post(client, "/api/my-printouts/", clinic.mother_auth, {"kind": "passport"}).status_code == 400


def test_an_expired_printout_says_so(client, clinic):
    body = post(client, printouts_url(clinic.pregnancy), clinic.provider_auth, {"kind": "antenatal_card"}).json()
    # What cleanup_media does after MOMCARE_PRINTOUT_HOURS: the bytes go.
    asset_id = PatientPrintout.objects.get(pk=body["id"]).asset_id
    assert asset_id is not None
    MediaAsset.objects.filter(pk=asset_id).update(blob_removed_at=timezone.now())
    again = client.get(f"/api/printouts/{body['id']}/", **clinic.provider_auth).json()
    assert again["status"] == "expired" and again["download"] is None


def test_the_executive_report_counts_births_contacts_and_screenings(client, clinic):
    record_birth(client, clinic, hours_ago=80)
    post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/visits/",
        clinic.provider_auth,
        {"kind": "pnc", "visited_at": (timezone.now() - timedelta(hours=30)).isoformat()},  # 50 h after
    )
    screening_services.record_screening(
        clinic.pregnancy, instrument="phq9", answers=[2] * 9, mode="interview", by=clinic.provider
    )
    report = client.get("/api/reports/executive/", **clinic.admin_auth).json()
    births = report["births"]
    assert births["births"] == 1 and births["by_mode"]["spontaneous_vaginal"] == 1
    assert births["pnc_within_24h"] == {"births": 0, "of": 1, "percent": 0.0}
    assert births["pnc_48_72h"]["births"] == 1 and births["by_outcome"]["live_birth"] == 1
    # One screening: shown as "<5" to the administrator (not her clinician).
    assert report["mental_health_screening"]["screenings"] == "<5"


def test_a_printout_finishing_after_her_transfer_is_not_built(clinic):
    """12 Dec review: a queued printout built after the transfer printed the
    receiving hospital's MRN and contacts in the sending hospital's PDF."""
    from momcare_platform.core.patients.models import Patient  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reports.printouts import run_printout  # noqa: PLC0415

    printout = PatientPrintout.objects.create(
        organization_id=clinic.a.org.pk,
        patient_id=clinic.patient.pk,
        pregnancy=clinic.pregnancy,
        kind=PatientPrintout.KIND_ANTENATAL_CARD,
        requested_by=clinic.nurse,
    )
    Patient.objects.filter(pk=clinic.patient.pk).update(organization=clinic.b.org)
    run_printout(printout)
    printout.refresh_from_db()
    assert printout.status == PatientPrintout.STATUS_FAILED and printout.asset is None
