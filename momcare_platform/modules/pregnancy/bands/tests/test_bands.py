"""NGO band inventory (Phase 10A): batches, the lifecycle table, live status
from Phase 5 pings, hospital loans, and the event log."""

from datetime import timedelta

import pytest
from django.db import connection
from django.db.utils import IntegrityError, InternalError, ProgrammingError
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import PASSWORD, make_coordinator, make_ngo
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.bands.models import BandEvent, BandLoan
from momcare_platform.modules.pregnancy.vitals.models import Device

pytestmark = pytest.mark.django_db

BANDS = "/api/ngo/bands/"


@pytest.fixture
def ngo(auth):
    made = make_ngo(band_code="HF")
    made.headers = auth(made.admin.email, PASSWORD)
    return made


def add(client, ngo, **body):
    return client.post(BANDS, data=body, content_type="application/json", **ngo.headers)


def act(client, ngo, band_id, action, **body):
    return client.post(f"{BANDS}{band_id}/{action}/", data=body, content_type="application/json", **ngo.headers)


def test_add_a_batch_with_generated_serials(client, ngo):
    response = add(client, ngo, batch="2026-A", quantity=3)
    assert response.status_code == 201, response.content
    serials = [b["serial"] for b in response.json()["results"]]
    assert serials == ["MCB-HF-0001", "MCB-HF-0002", "MCB-HF-0003"]
    assert all(b["status"] == "in_stock" and b["events"][0]["type"] == "added" for b in response.json()["results"])
    more = add(client, ngo, batch="2026-B", quantity=1).json()["results"]
    assert more[0]["serial"] == "MCB-HF-0004"
    band = Device.objects.get(serial_number="MCB-HF-0001")
    assert band.owner_ngo_id == ngo.ngo.pk and band.organization_id is None


def test_add_explicit_serials_and_refuse_taken_ones(client, ngo, make_hospital):
    hospital = make_hospital("Serial Hospital")
    Device.objects.create(organization=hospital.org, serial_number="SN-TAKEN-1")
    response = add(client, ngo, batch="HW", serials=["SN-NEW-1", "SN-TAKEN-1"])
    assert response.status_code == 400
    assert response.json()["code"] == "serial_taken"
    assert not Device.objects.filter(serial_number="SN-NEW-1").exists()
    assert add(client, ngo, batch="HW", serials=["SN-NEW-1", "SN-NEW-2"]).status_code == 201


@pytest.mark.parametrize(
    "body",
    [{"batch": " ", "quantity": 2}, {"batch": "B", "quantity": 0}, {"batch": "B", "quantity": 201}, {"batch": "B"}],
)
def test_batch_validation(client, ngo, body):
    assert add(client, ngo, **body).status_code == 400


def test_an_ngo_band_must_have_exactly_one_owner(ngo, make_hospital):
    hospital = make_hospital("Owner Hospital")
    with pytest.raises(IntegrityError):
        Device.objects.create(
            serial_number="BOTH-1", organization=hospital.org, owner_ngo=ngo.ngo, ngo_status="in_stock"
        )


def test_neither_owner_is_refused(ngo):
    with pytest.raises(IntegrityError):
        Device.objects.create(serial_number="NONE-1")


# The frontend's rules (ngoRepository.ts): which action is allowed from which
# lifecycle state.
ALLOWED = {
    "in_stock": {"retire": "retired", "lend": "deployed"},
    "deployed": {"recall": "recall_pending", "return": "returned"},
    "recall_pending": {"return": "returned"},
    "returned": {"restock": "in_stock", "retire": "retired"},
    "retired": {},
}


@pytest.mark.parametrize("start", list(ALLOWED))
@pytest.mark.parametrize("action", ["recall", "return", "restock", "retire", "lend"])
def test_lifecycle_table(client, ngo, make_hospital, start, action):
    hospital = make_hospital("Lifecycle Hospital")
    band = services.add_bands(ngo.ngo, batch="L", by=ngo.admin, quantity=1)[0]
    Device.objects.filter(pk=band.pk).update(ngo_status=start)
    body = {"reason": "Strap broken beyond repair"}
    if action == "lend":
        body = {"organization": str(hospital.org.pk), "subsidy_level": "partial"}
    response = act(client, ngo, band.pk, action, **body)
    band.refresh_from_db()
    expected = ALLOWED[start].get(action)
    if expected is None:
        assert response.status_code == 400, response.content
        assert band.ngo_status == start
    else:
        assert response.status_code == 200, response.content
        assert band.ngo_status == expected


def test_retire_needs_a_reason(client, ngo):
    band = services.add_bands(ngo.ngo, batch="R", by=ngo.admin, quantity=1)[0]
    response = act(client, ngo, band.pk, "retire", reason="  ")
    assert response.status_code == 400 and response.json()["code"] == "reason_required"


def test_lend_to_a_hospital_then_the_hospital_can_use_it(client, ngo, make_hospital, auth):
    from momcare_platform.core.ngo.tests.fixtures import enrol, make_app_mother

    hospital = make_hospital("Borrower Hospital")
    band = services.add_bands(ngo.ngo, batch="H", by=ngo.admin, quantity=1)[0]
    response = act(client, ngo, band.pk, "lend", organization=str(hospital.org.pk), subsidy_level="full")
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "deployed" and body["hospital_name"] == "Borrower Hospital"
    assert body["loan"]["borrower"] == "hospital" and body["loan"]["subsidy_level"] == "full"
    staff = auth(hospital.admin.email)
    listed = client.get("/api/devices/", **staff).json()["results"]
    assert [d["serial_number"] for d in listed] == [band.serial_number]
    assert listed[0]["is_ngo_owned"] is True
    # The hospital can put it on its patient, but cannot change its status.
    patient = enrol(make_app_mother("wearer@borrow.test"), hospital)
    assigned = client.post(
        f"/api/pregnancies/{patient.current_pregnancy.pk}/device/",
        data={"device_id": str(band.pk)},
        content_type="application/json",
        **staff,
    )
    assert assigned.status_code == 200, assigned.content
    refused = client.post(
        f"/api/devices/{band.pk}/status/", data={"status": "faulty"}, content_type="application/json", **staff
    )
    assert refused.status_code == 400
    # Another hospital never sees it.
    other = auth(make_hospital("Other Borrower").admin.email)
    assert client.get(f"/api/devices/{band.pk}/", **other).status_code == 404


def test_lend_to_an_unknown_or_unapproved_hospital(client, ngo, make_hospital):
    band = services.add_bands(ngo.ngo, batch="H", by=ngo.admin, quantity=1)[0]
    pending = make_hospital("Pending Borrower", status="pending")
    response = act(client, ngo, band.pk, "lend", organization=str(pending.org.pk))
    assert response.status_code == 404


def test_live_status_offline_and_low_battery(client, ngo, make_hospital):
    hospital = make_hospital("Live Hospital")
    band = services.add_bands(ngo.ngo, batch="LS", by=ngo.admin, quantity=1)[0]
    loan = services.lend_to_hospital(band, organization_id=hospital.org.pk, by=ngo.admin, subsidy_level="standard")
    now = timezone.now()
    BandLoan.objects.filter(pk=loan.pk).update(loaned_at=now - timedelta(days=1))  # syncs below are this loan's
    Device.objects.filter(pk=band.pk).update(last_seen_at=now - timedelta(minutes=5), battery_pct=80)
    assert client.get(f"{BANDS}{band.pk}/", **ngo.headers).json()["status"] == "deployed"
    Device.objects.filter(pk=band.pk).update(battery_pct=12)
    assert client.get(f"{BANDS}{band.pk}/", **ngo.headers).json()["status"] == "low_battery"
    Device.objects.filter(pk=band.pk).update(last_seen_at=now - timedelta(hours=5))
    assert client.get(f"{BANDS}{band.pk}/", **ngo.headers).json()["status"] == "offline"
    rows = client.get(f"{BANDS}?status=offline", **ngo.headers).json()["results"]
    assert [r["id"] for r in rows] == [str(band.pk)]
    summary = client.get("/api/ngo/dashboard/", **ngo.headers).json()["band_summary"]
    assert summary["needs_attention"] == 1 and summary["deployed"] == 1


def test_return_closes_the_loan_and_logs_events_in_order(client, ngo, make_hospital):
    hospital = make_hospital("Return Hospital")
    band = services.add_bands(ngo.ngo, batch="RT", by=ngo.admin, quantity=1)[0]
    act(client, ngo, band.pk, "lend", organization=str(hospital.org.pk))
    act(client, ngo, band.pk, "recall", reason="Needed for another mother")
    body = act(client, ngo, band.pk, "return").json()
    assert body["status"] == "returned" and body["loan"] is None
    assert [e["type"] for e in body["events"]] == ["added", "loaned", "recall_requested", "returned"]
    assert BandLoan.objects.get(device=band).returned_at is not None
    band.refresh_from_db()
    assert band.loaned_organization_id is None
    restocked = act(client, ngo, band.pk, "restock").json()
    assert restocked["status"] == "in_stock"


def test_band_events_are_append_only(ngo):
    band = services.add_bands(ngo.ngo, batch="AO", by=ngo.admin, quantity=1)[0]
    event = BandEvent.objects.get(device=band)
    with pytest.raises(RuntimeError):
        event.save()
    with pytest.raises((InternalError, ProgrammingError)), connection.cursor() as cursor:
        cursor.execute("SAVEPOINT ao")
        try:
            cursor.execute("UPDATE bands_bandevent SET note = 'rewritten'")
        finally:
            cursor.execute("ROLLBACK TO SAVEPOINT ao")


def test_coordinator_runs_bands_too(client, ngo, auth):
    coordinator = make_coordinator(ngo.ngo, "c@bands.test")
    headers = auth(coordinator.email, PASSWORD)
    response = client.post(BANDS, data={"batch": "C", "quantity": 1}, content_type="application/json", **headers)
    assert response.status_code == 201


def test_hospital_picker_lists_approved_hospitals_names_only(client, ngo, make_hospital):
    make_hospital("Approved Picker")
    make_hospital("Pending Picker", status="pending")
    rows = client.get("/api/ngo/hospitals/?search=picker", **ngo.headers).json()["results"]
    assert [r["name"] for r in rows] == ["Approved Picker"]
    assert set(rows[0]) == {"id", "name", "city"}


def test_returning_a_band_ends_its_last_wearers_open_notices(client, ngo, make_hospital):
    """Left open, check_device_offline skipped the band and its next wearer
    never got a "no data" notice (12 Dec 2026)."""
    from momcare_platform.core.ngo.tests.fixtures import enrol, make_app_mother  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.models import DeviceEvent  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.services import assign_device  # noqa: PLC0415

    hospital = make_hospital("Notice Hospital")
    band = services.add_bands(ngo.ngo, batch="NT", by=ngo.admin, quantity=1)[0]
    services.lend_to_hospital(band, organization_id=hospital.org.pk, by=ngo.admin, subsidy_level="standard")
    band.refresh_from_db()
    patient = enrol(make_app_mother("wearer@notice.test"), hospital)
    assign_device(device=band, pregnancy=patient.current_pregnancy)
    notice = DeviceEvent.objects.create(
        organization=hospital.org, device=band, event_type=DeviceEvent.TYPE_OFFLINE, message="No data"
    )
    act(client, ngo, band.pk, "recall", reason="Back to stock")
    assert act(client, ngo, band.pk, "return").status_code == 200
    notice.refresh_from_db()
    assert notice.resolved_at is not None


def test_a_borrowing_hospital_cannot_edit_the_ngos_band(client, ngo, make_hospital, auth):
    """Its model decides whether readings are flagged unverified; the PATCH
    took any band the hospital could see (12 Dec 2026)."""
    hospital = make_hospital("Editing Borrower")
    band = services.add_bands(ngo.ngo, batch="ED", by=ngo.admin, quantity=1)[0]
    services.lend_to_hospital(band, organization_id=hospital.org.pk, by=ngo.admin, subsidy_level="standard")
    response = client.patch(
        f"/api/devices/{band.pk}/",
        data={"notes": "ours now"},
        content_type="application/json",
        **auth(hospital.admin.email),
    )
    assert response.status_code == 403
    band.refresh_from_db()
    assert band.notes == ""


def test_a_serial_differing_only_in_case_is_already_taken(client, ngo, make_hospital):
    """Pairing matches serials case-insensitively; registration did not (12 Dec 2026)."""
    hospital = make_hospital("Case Serial Hospital")
    Device.objects.create(organization=hospital.org, serial_number="SN-CASE-1")
    response = add(client, ngo, batch="HW", serials=["sn-case-1"])
    assert response.status_code == 400 and response.json()["code"] == "serial_taken"
