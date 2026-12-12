"""Band applications (Phase 10A): "Apply for a Band" from her app before
enrolment (D18), consent-gated visibility (D22), the NGO's decisions and
allocation, the band sending data only once she is enrolled, and a hospital
applying for its patient."""

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import (
    CLINICAL_KEYS,
    MOTHER_PASSWORD,
    PASSWORD,
    district,
    enrol,
    keys_in,
    make_app_mother,
    make_ngo,
    punjab,
    sindh,
)
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.consents import has_consent, record_consent
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.bands.models import BandApplication, BandLoan
from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading

pytestmark = pytest.mark.django_db

MINE = "/api/my-band-applications/"
NGO_APPS = "/api/ngo/band-applications/"


@pytest.fixture
def world(auth):
    made = make_ngo(band_code="HF")
    mother = make_app_mother("ayesha@app.test")
    made.headers = auth(made.admin.email, PASSWORD)
    made.mother = mother
    made.mine = auth(mother.email, MOTHER_PASSWORD)
    return made


def apply(client, world, **overrides):
    body = {"ngo": str(world.ngo.pk), "admin1": punjab().pk, "note": "I live far from the clinic.", "consent": True}
    body.update(overrides)
    return client.post(MINE, data=body, content_type="application/json", **world.mine)


def test_she_applies_before_any_hospital_enrolment(client, world):
    assert world.mother.organization_id is None
    response = apply(client, world)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["status"] == "pending" and body["ngo"]["name"] == "Hope Foundation"
    assert body["area"]["province"] == "Punjab"
    # The form records her consent (D22).
    assert has_consent(world.mother, "ngo_band_programme")
    listed = client.get(MINE, **world.mine).json()
    assert listed["count"] == 1


def test_consent_is_required(client, world):
    response = apply(client, world, consent=False)
    assert response.status_code == 400 and response.json()["code"] == "consent_required"
    assert not BandApplication.objects.exists()


def test_the_ngo_must_cover_her_area(client, world):
    response = apply(client, world, admin1=sindh().pk)
    assert response.status_code == 400 and response.json()["code"] == "area_not_covered"


def test_a_district_inside_a_covered_province_is_covered(client, world):
    assert apply(client, world, admin2=district("Lahore").pk).status_code == 201


def test_one_waiting_application_per_ngo(client, world):
    apply(client, world)
    assert apply(client, world).status_code == 409


def test_an_unverified_ngo_cannot_be_applied_to(client, world):
    pending = make_ngo("Pending NGO", status="pending", band_code="PN")
    assert apply(client, world, ngo=str(pending.ngo.pk)).status_code == 404


def test_only_patients_use_her_endpoint(client, world, auth, make_hospital):
    staff = auth(make_hospital("App Hospital").admin.email)
    assert client.get(MINE, **staff).status_code == 403
    assert client.get(MINE, **world.headers).status_code == 403


def test_the_ngo_sees_her_name_and_area_only_while_she_consents(client, world):
    apply(client, world)
    row = client.get(NGO_APPS, **world.headers).json()["results"][0]
    assert row["applicant_name"] == "Ayesha Bibi" and row["area"]["province"] == "Punjab"
    assert row["consent_active"] is True and row["source"] == "mother_app"
    assert keys_in(row) & CLINICAL_KEYS == set()
    record_consent(
        purpose="ngo_band_programme",
        status="withdrawn",
        recorded_by=world.mother,
        recorded_via="patient_app",
        user=world.mother,
    )
    row = client.get(NGO_APPS, **world.headers).json()["results"][0]
    assert row["applicant_name"] is None and row["area"] is None and row["applicant_note"] is None
    assert row["consent_active"] is False


def test_approve_allocate_and_tell_her(client, world):
    application_id = apply(client, world).json()["id"]
    services.add_bands(world.ngo, batch="A", by=world.admin, quantity=2)
    url = f"{NGO_APPS}{application_id}/"
    # Allocation needs an approval first.
    assert client.post(f"{url}allocate/", **world.headers).json()["code"] == "not_approved"
    response = client.patch(
        url,
        data={"eligibility_notes": "Lives 30 km away; no phone charger."},
        content_type="application/json",
        **world.headers,
    )
    assert response.json()["eligibility_notes"] == "Lives 30 km away; no phone charger."
    assert client.post(f"{url}approve/", **world.headers).json()["status"] == "approved"
    assert client.post(f"{url}approve/", **world.headers).json()["code"] == "already_decided"
    response = client.post(
        f"{url}allocate/",
        data={"subsidy_level": "full", "due_back_on": str((timezone.now() + timedelta(days=200)).date())},
        content_type="application/json",
        **world.headers,
    )
    assert response.status_code == 200, response.content
    assert response.json()["allocated_band_serial"] == "MCB-HF-0001"
    assert client.post(f"{url}allocate/", **world.headers).json()["code"] == "already_allocated"
    loan = BandLoan.objects.get(application_id=application_id)
    assert loan.borrower_kind == "mother" and loan.borrower_user == world.mother and loan.subsidy_level == "full"
    band = client.get(f"/api/ngo/bands/{loan.device_id}/", **world.headers).json()
    assert band["status"] == "deployed" and band["holder_name"] == "Ayesha Bibi"
    types = list(Notification.objects.filter(recipient=world.mother).values_list("notification_type", flat=True))
    assert types.count("band_application_updated") == 2  # approved, then the band is ready
    mine = client.get(MINE, **world.mine).json()["results"][0]
    assert mine["allocated_band_serial"] == "MCB-HF-0001"


def test_reject_needs_a_reason_and_tells_her(client, world):
    application_id = apply(client, world).json()["id"]
    url = f"{NGO_APPS}{application_id}/reject/"
    assert client.post(url, data={"note": " "}, content_type="application/json", **world.headers).status_code == 400
    response = client.post(
        url, data={"note": "Outside our programme's age group."}, content_type="application/json", **world.headers
    )
    assert response.json()["status"] == "rejected"
    note = Notification.objects.get(recipient=world.mother)
    assert "Outside our programme" in note.message


def test_allocation_refused_without_stock_or_after_consent_withdrawal(client, world):
    application_id = apply(client, world).json()["id"]
    client.post(f"{NGO_APPS}{application_id}/approve/", **world.headers)
    assert client.post(f"{NGO_APPS}{application_id}/allocate/", **world.headers).json()["code"] == "no_stock"
    services.add_bands(world.ngo, batch="A", by=world.admin, quantity=1)
    record_consent(
        purpose="ngo_band_programme",
        status="withdrawn",
        recorded_by=world.mother,
        recorded_via="patient_app",
        user=world.mother,
    )
    assert client.post(f"{NGO_APPS}{application_id}/allocate/", **world.headers).json()["code"] == "consent_withdrawn"


def test_the_band_sends_data_only_once_she_is_enrolled(client, world, make_hospital, auth):
    """D18: before enrolment her app cannot pair the band; once a hospital
    takes her on she pairs it, its windows become her hospital's readings, and
    the NGO still sees only battery and last sync."""
    application_id = apply(client, world).json()["id"]
    services.add_bands(world.ngo, batch="A", by=world.admin, quantity=1)
    client.post(f"{NGO_APPS}{application_id}/approve/", **world.headers)
    client.post(f"{NGO_APPS}{application_id}/allocate/", **world.headers)
    serial = "MCB-HF-0001"
    before = client.post(
        "/api/my-device/pair/", data={"serial_number": serial}, content_type="application/json", **world.mine
    )
    assert before.status_code == 403 and before.json()["code"] == "enrolment_required"

    hospital = make_hospital("Her Hospital")
    patient = enrol(world.mother, hospital)
    mine = auth(world.mother.email, MOTHER_PASSWORD)  # a fresh token carries her hospital
    paired = client.post(
        "/api/my-device/pair/", data={"serial_number": serial}, content_type="application/json", **mine
    )
    assert paired.status_code == 200, paired.content
    band = Device.objects.get(serial_number=serial)
    assert band.assigned_pregnancy == patient.current_pregnancy and band.paired_at is not None
    # Her hospital sees the band on its patient; it is not in another's list.
    staff = auth(hospital.admin.email)
    assert any(d["serial_number"] == serial for d in client.get("/api/devices/", **staff).json()["results"])
    # A window from her phone (an hour after pairing) becomes her hospital's reading.
    from momcare_platform.modules.pregnancy.vitals import simulator

    hour_ago = timezone.now() - timedelta(hours=1)
    Device.objects.filter(pk=band.pk).update(paired_at=hour_ago, assigned_at=hour_ago)
    windows = simulator.generate("normal", 1, seed=1)
    uploaded = client.post(
        "/api/my-device/windows/", data={"windows": windows}, content_type="application/json", **mine
    )
    assert uploaded.status_code in (200, 201), uploaded.content
    assert VitalReading.objects.filter(pregnancy=patient.current_pregnancy, device=band).exists()
    status = client.post(
        "/api/my-device/status/", data={"battery_pct": 71, "connected": True}, content_type="application/json", **mine
    )
    assert status.status_code == 200, status.content
    body = client.get(f"/api/ngo/bands/{band.pk}/", **world.headers).json()
    assert body["battery_percent"] == 71 and body["last_sync_at"] is not None
    assert keys_in(body) & CLINICAL_KEYS == set()


def test_another_mother_cannot_pair_her_band(client, world, make_hospital, auth):
    application_id = apply(client, world).json()["id"]
    services.add_bands(world.ngo, batch="A", by=world.admin, quantity=1)
    client.post(f"{NGO_APPS}{application_id}/approve/", **world.headers)
    client.post(f"{NGO_APPS}{application_id}/allocate/", **world.headers)
    hospital = make_hospital("Thief Hospital")
    thief = make_app_mother("other@app.test", first_name="Sara")
    enrol(thief, hospital)
    headers = auth(thief.email, MOTHER_PASSWORD)
    response = client.post(
        "/api/my-device/pair/", data={"serial_number": "MCB-HF-0001"}, content_type="application/json", **headers
    )
    assert response.status_code == 404


def test_a_hospital_applies_for_its_patient(client, world, make_hospital, auth):
    hospital = make_hospital("Applying Hospital")
    patient = enrol(make_app_mother("hosp-mother@app.test", first_name="Hina"), hospital)
    patient.admin1 = punjab()
    patient.save(update_fields=["admin1", "updated_at"])
    staff = auth(hospital.admin.email)
    body: dict[str, object] = {
        "patient": str(patient.pk),
        "ngo": str(world.ngo.pk),
        "note": "Twin pregnancy, lives far away.",
    }
    response = client.post("/api/band-applications/", data=body, content_type="application/json", **staff)
    assert response.status_code == 400 and response.json()["code"] == "consent_required"
    body["consent_confirmed"] = True
    response = client.post("/api/band-applications/", data=body, content_type="application/json", **staff)
    assert response.status_code == 201, response.content
    assert has_consent(patient, "ngo_band_programme")
    row = client.get(NGO_APPS, **world.headers).json()["results"][0]
    assert row["source"] == "hospital" and row["hospital_name"] == "Applying Hospital"
    assert row["applicant_name"] == "Hina Bibi"
    listed = client.get("/api/band-applications/", **staff).json()
    assert listed["count"] == 1 and listed["results"][0]["ngo"]["name"] == "Hope Foundation"
    # Another hospital cannot see it, nor apply for this patient.
    other = auth(make_hospital("Other Applying").admin.email)
    assert client.get("/api/band-applications/", **other).json()["count"] == 0
    assert (
        client.post("/api/band-applications/", data=body, content_type="application/json", **other).status_code == 404
    )


def test_ngo_application_endpoints_never_carry_clinical_keys(client, world, make_hospital):
    hospital = make_hospital("Clinical Data Hospital")
    patient = enrol(world.mother, hospital)
    VitalReading.objects.create(
        pregnancy=patient.current_pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(minutes=2),
        systolic_bp=150,
        diastolic_bp=95,
    )
    application_id = apply(client, world).json()["id"]
    services.add_bands(world.ngo, batch="A", by=world.admin, quantity=1)
    client.post(f"{NGO_APPS}{application_id}/approve/", **world.headers)
    client.post(f"{NGO_APPS}{application_id}/allocate/", **world.headers)
    services.generate_tasks(now=timezone.now() + timedelta(hours=6))
    for url in (
        "/api/ngo/dashboard/",
        "/api/ngo/profile/",
        "/api/ngo/bands/",
        NGO_APPS,
        f"{NGO_APPS}{application_id}/",
        "/api/ngo/tasks/",
        "/api/ngo/members/",
        "/api/ngo/service-areas/",
    ):
        response = client.get(url, **world.headers)
        assert response.status_code == 200, url
        leaked = keys_in(response.json()) & CLINICAL_KEYS
        assert leaked == set(), (url, leaked)
        text = response.content.decode()
        assert str(patient.pk) not in text and str(patient.current_pregnancy.pk) not in text, url


def test_a_hospital_loan_hides_her_name_once_she_withdraws(client, world, make_hospital, auth):
    """A patient with no app account: the hospital applies, the NGO allocates,
    her name rides on the loan -- and goes once she withdraws (12 Dec 2026:
    the band payload kept showing it, the application payload did not)."""
    from momcare_platform.core.patients.services import onboard_patient  # noqa: PLC0415

    hospital = make_hospital("No App Hospital")
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Sana", "last_name": "Bibi", "admin1": punjab()},
        pregnancy_data={"lmp": timezone.localdate() - timedelta(weeks=20)},
    )
    staff = auth(hospital.admin.email)
    body = {"patient": str(patient.pk), "ngo": str(world.ngo.pk), "consent_confirmed": True}
    response = client.post("/api/band-applications/", data=body, content_type="application/json", **staff)
    assert response.status_code == 201, response.content
    application_id = response.json()["id"]
    services.add_bands(world.ngo, batch="A", by=world.admin, quantity=1)
    url = f"{NGO_APPS}{application_id}/"
    assert client.post(f"{url}approve/", **world.headers).status_code == 200
    assert client.post(f"{url}allocate/", **world.headers).status_code == 200
    loan = BandLoan.objects.get(application_id=application_id)
    assert loan.borrower_kind == "hospital"
    band_url = f"/api/ngo/bands/{loan.device_id}/"
    assert client.get(band_url, **world.headers).json()["holder_name"] == "Sana Bibi"

    record_consent(
        purpose="ngo_band_programme",
        status="withdrawn",
        recorded_by=hospital.admin,
        recorded_via="staff",
        patient=patient,
    )

    assert client.get(band_url, **world.headers).json()["holder_name"] in (None, "")
