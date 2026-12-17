"""NGO tenancy (Phase 10A): sign-in and lock-out, cross-NGO 404s, and -- the
hard data rule -- Postgres itself refusing an NGO session every hospital row.

The database tests run the queries as a freshly created NOBYPASSRLS role inside
the test's own transaction (``CREATE ROLE`` and ``GRANT`` are transactional in
Postgres, so the rollback at the end of the test removes them): the policies
are exercised for real, the way the restricted production role meets them,
without committing anything to the shared test database.
"""

import uuid
from datetime import timedelta

import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone

from momcare_platform.core.ngo.models import Ngo, NgoServiceArea
from momcare_platform.core.ngo.tests.fixtures import PASSWORD, enrol, make_app_mother, make_coordinator, make_ngo
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.bands.models import BandApplication, BandLoan, NgoTask
from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading

pytestmark = pytest.mark.django_db


# ── Sign-in, portal routing and lock-out ────────────────────────────────────


def login(client, email, password=PASSWORD):
    return client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )


def bearer(response) -> dict:
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def test_ngo_admin_signs_in_through_the_same_login_and_me_says_ngo(client):
    made = make_ngo()
    response = login(client, made.admin.email)
    assert response.status_code == 200, response.content
    user = response.json()["user"]
    assert user["portal"] == "ngo"
    assert user["role_code"] == "ngo_admin"
    assert user["ngo_id"] == str(made.ngo.pk) and user["ngo_name"] == "Hope Foundation"
    assert user["organization_id"] is None
    me = client.get("/api/auth/me/", **bearer(response)).json()
    assert me["portal"] == "ngo" and me["ngo_id"] == str(made.ngo.pk)


def test_portal_kind_for_the_other_accounts(client, make_hospital, auth):
    hospital = make_hospital("Portal Hospital")
    assert client.get("/api/auth/me/", **auth(hospital.admin.email)).json()["portal"] == "hospital"


@pytest.mark.parametrize(
    "status", [Ngo.STATUS_PENDING, Ngo.STATUS_UNDER_REVIEW, Ngo.STATUS_REJECTED, Ngo.STATUS_SUSPENDED]
)
def test_only_a_verified_ngo_signs_in(client, status):
    made = make_ngo(status=status)
    response = login(client, made.admin.email)
    assert response.status_code == 403
    assert response.json()["ngo_status"] == status


def test_suspending_the_ngo_locks_out_a_live_token_at_once(client):
    made = make_ngo()
    headers = bearer(login(client, made.admin.email))
    assert client.get("/api/ngo/profile/", **headers).status_code == 200
    made.ngo.status = Ngo.STATUS_SUSPENDED
    made.ngo.save()
    response = client.get("/api/ngo/profile/", **headers)
    assert response.status_code == 401
    assert response.json()["code"] == "ngo_access_denied"


def test_a_deactivated_member_is_locked_out(client):
    made = make_ngo()
    coordinator = make_coordinator(made.ngo, "sana@hope.test")
    headers = bearer(login(client, coordinator.email))
    admin = bearer(login(client, made.admin.email))
    assert client.post(f"/api/ngo/members/{coordinator.pk}/deactivate/", **admin).status_code == 200
    assert client.get("/api/ngo/profile/", **headers).status_code == 401
    assert login(client, coordinator.email).status_code in (401, 403)


def test_refresh_keeps_the_ngo_claim(client):
    made = make_ngo()
    login(client, made.admin.email)
    refreshed = client.post("/api/auth/refresh/")
    assert refreshed.status_code == 200
    assert client.get("/api/ngo/profile/", **bearer(refreshed)).status_code == 200


# ── Application-level scoping: another NGO's ids are 404 ────────────────────


def test_another_ngos_records_are_404(client):
    ours = make_ngo("Our NGO", band_code="OUR")
    theirs = make_ngo("Their NGO", band_code="THR")
    headers = bearer(login(client, ours.admin.email))
    their_member = make_coordinator(theirs.ngo, "c@their.test")
    their_area = NgoServiceArea.objects.get(ngo=theirs.ngo)
    their_band = band_services.add_bands(theirs.ngo, batch="B", by=theirs.admin, quantity=1)[0]
    mother = make_app_mother("m@their.test")
    their_application = BandApplication.objects.create(
        ngo=theirs.ngo,
        source="mother_app",
        applicant_user=mother,
        applicant_name="Ayesha Bibi",
        country_code="PK",
        admin1=their_area.admin1,
    )
    their_task = NgoTask.objects.create(
        ngo=theirs.ngo, task_type="band_offline", device=their_band, title="x", due_at=timezone.now()
    )
    for url in (
        f"/api/ngo/members/{their_member.pk}/",
        f"/api/ngo/service-areas/{their_area.pk}/",
        f"/api/ngo/bands/{their_band.pk}/",
        f"/api/ngo/band-applications/{their_application.pk}/",
        f"/api/ngo/tasks/{their_task.pk}/",
    ):
        assert client.get(url, **headers).status_code == 404, url
    for url in (
        f"/api/ngo/members/{their_member.pk}/deactivate/",
        f"/api/ngo/bands/{their_band.pk}/recall/",
        f"/api/ngo/band-applications/{their_application.pk}/approve/",
        f"/api/ngo/tasks/{their_task.pk}/complete/",
    ):
        assert client.post(url, **headers).status_code == 404, url
    assert client.delete(f"/api/ngo/service-areas/{their_area.pk}/", **headers).status_code == 404
    # And the lists show only our own.
    assert client.get("/api/ngo/bands/", **headers).json()["count"] == 0
    assert client.get("/api/ngo/members/", **headers).json()["count"] == 1


def test_hospital_endpoints_give_an_ngo_user_nothing(client, make_hospital, auth):
    hospital = make_hospital("Clinical Hospital")
    mother = make_app_mother("hidden@mother.test")
    enrol(mother, hospital)
    made = make_ngo()
    headers = bearer(login(client, made.admin.email))
    for url in ("/api/patients/", "/api/alerts/", "/api/staff/", "/api/devices/", "/api/locations/"):
        response = client.get(url, **headers)
        assert response.status_code in (403, 404) or response.json().get("count") == 0, (url, response.content)
    assert client.get("/api/organization/me/", **headers).status_code in (403, 404)


@pytest.mark.parametrize(
    "url",
    ["/api/ngo/profile/", "/api/ngo/dashboard/", "/api/ngo/bands/", "/api/ngo/members/", "/api/ngo/tasks/"],
)
def test_ngo_portal_is_closed_to_hospital_staff_and_patients(client, make_hospital, auth, url):
    hospital = make_hospital("Nosy Hospital")
    assert client.get(url, **auth(hospital.admin.email)).status_code == 403
    assert client.get(url).status_code == 401


# ── Postgres RLS: an NGO session reads zero hospital rows ───────────────────


def _probe_role(cursor) -> str:
    role = f"ngo_probe_{uuid.uuid4().hex[:10]}"
    cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
    cursor.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    return role


def _count_as(cursor, role, table, *, org=None, ngo=None, where: str = "") -> int:
    cursor.execute("SAVEPOINT probe")
    try:
        cursor.execute(f'SET LOCAL ROLE "{role}"')
        cursor.execute("SELECT set_config('app.rls_bypass', '', true)")
        cursor.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org) if org else ""])
        cursor.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo) if ngo else ""])
        cursor.execute(f"SELECT count(*) FROM {table} {where}")  # noqa: S608 - table names from pg_policies
        return cursor.fetchone()[0]
    finally:
        cursor.execute("ROLLBACK TO SAVEPOINT probe")


@pytest.fixture
def two_worlds(make_hospital, make_staff):
    """A hospital full of clinical data, and an NGO with a band on loan to one
    of that hospital's patients (paired, so the band row joins both worlds)."""
    hospital = make_hospital("RLS Hospital")
    make_staff(hospital.org, "provider", "provider@rls.test")
    mother = make_app_mother("mother@rls.test")
    patient = enrol(mother, hospital)
    pregnancy = patient.current_pregnancy
    VitalReading.objects.create(
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(minutes=3),
        systolic_bp=185,
        diastolic_bp=125,
        heart_rate=130,
        body_temp_f=103,
        hemoglobin=6,
        blood_glucose=250,
        age=35,
        stress_score=9,
        phys_activity_score=1,
    )
    Device.objects.create(organization=hospital.org, serial_number="HOSP-0001")
    made = make_ngo("RLS NGO", band_code="RLS")
    other = make_ngo("Other NGO", band_code="OTH")
    band = band_services.add_bands(made.ngo, batch="B1", by=made.admin, quantity=2)[0]
    band_services.add_bands(other.ngo, batch="X", by=other.admin, quantity=1)
    application = band_services.submit_mother_application(
        mother,
        ngo=made.ngo,
        admin1=NgoServiceArea.objects.get(ngo=made.ngo).admin1,
        admin2=None,
        country_code="PK",
        note="",
        consent=True,
    )
    band_services.decide_application(application, approve=True, note="", by=made.admin)
    band_services.allocate(application, by=made.admin, device=band, subsidy_level="full")
    from momcare_platform.modules.pregnancy.vitals.devices import pair_device  # noqa: PLC0415

    pair_device(pregnancy=pregnancy, serial_number=band.serial_number, actor=mother)
    return type("W", (), {"hospital": hospital, "ngo": made.ngo, "other": other.ngo, "band": band, "mother": mother})


def _hospital_only_tables(cursor) -> list[str]:
    cursor.execute(
        "SELECT DISTINCT tablename FROM pg_policies WHERE schemaname = 'public' "
        "AND qual LIKE '%current_org_id%' AND qual NOT LIKE '%current_ngo_id%'"
    )
    return sorted(row[0] for row in cursor.fetchall())


def test_an_ngo_session_reads_zero_rows_of_every_hospital_table(two_worlds):
    with connection.cursor() as cursor:
        role = _probe_role(cursor)
        tables = _hospital_only_tables(cursor)
        # The clinical core is among them, by construction.
        for clinical in (
            "patients_patient",
            "patients_pregnancy",
            "monitoring_vitalreading",
            "monitoring_riskassessment",
            "alerts_alert",
            "monitoring_deviceevent",
            "organization_organization",
            "staff_staff",
        ):
            assert clinical in tables
        # Sanity: the hospital itself sees its own clinical rows.
        assert _count_as(cursor, role, "monitoring_vitalreading", org=two_worlds.hospital.org.pk) == 1
        assert _count_as(cursor, role, "alerts_alert", org=two_worlds.hospital.org.pk) >= 1
        seen = {t: _count_as(cursor, role, t, ngo=two_worlds.ngo.pk) for t in tables}
        # The one exception is not hospital data: the platform tier of the AI
        # summary templates (organization null) is shared reference content
        # every session reads by design. Not one hospital's template leaks.
        assert {t for t, n in seen.items() if n} <= {"ai_aisummarytemplate"}
        assert (
            _count_as(
                cursor, role, "ai_aisummarytemplate", ngo=two_worlds.ngo.pk, where="WHERE organization_id IS NOT NULL"
            )
            == 0
        )


def test_an_ngo_session_sees_only_its_own_ngo_rows(two_worlds):
    ngo = two_worlds.ngo
    with connection.cursor() as cursor:
        role = _probe_role(cursor)
        assert _count_as(cursor, role, "ngo_ngo", ngo=ngo.pk) == 1
        assert _count_as(cursor, role, "monitoring_device", ngo=ngo.pk) == 2  # its two bands, not the hospital's
        assert _count_as(cursor, role, "bands_bandloan", ngo=ngo.pk) == 1
        assert _count_as(cursor, role, "bands_bandapplication", ngo=ngo.pk) == 1
        assert _count_as(cursor, role, "bands_bandevent", ngo=ngo.pk) >= 3
        assert _count_as(cursor, role, "ngo_ngoservicearea", ngo=ngo.pk) == 1
        # Accounts: its own admin only -- never the mother, never hospital staff.
        assert _count_as(cursor, role, "users_user", ngo=ngo.pk) == 1
        # The other NGO's rows are invisible.
        assert _count_as(cursor, role, "monitoring_device", ngo=two_worlds.other.pk) == 1


def test_no_tenant_variable_means_no_ngo_rows(two_worlds):
    with connection.cursor() as cursor:
        role = _probe_role(cursor)
        for table in (
            "ngo_ngo",
            "ngo_ngodocument",
            "ngo_ngoservicearea",
            "ngo_ngoinforequest",
            "bands_bandloan",
            "bands_bandapplication",
            "bands_bandevent",
            "bands_ngotask",
            "monitoring_device",
        ):
            assert _count_as(cursor, role, table) == 0, table


def test_a_hospital_session_sees_no_ngo_row_but_the_band_its_patient_wears(two_worlds):
    org = two_worlds.hospital.org.pk
    with connection.cursor() as cursor:
        role = _probe_role(cursor)
        for table in ("ngo_ngo", "ngo_ngoservicearea", "bands_bandloan", "bands_bandevent", "bands_ngotask"):
            assert _count_as(cursor, role, table, org=org) == 0, table
        # Its own band + the NGO band on its patient's pregnancy (the wearer clause).
        assert _count_as(cursor, role, "monitoring_device", org=org) == 2
        # Her application came from her app, not this hospital: not its row.
        assert _count_as(cursor, role, "bands_bandapplication", org=org) == 0


def test_the_band_row_carries_no_reading_for_the_ngo(two_worlds, client):
    """End to end: the band she wears sends a status ping; the NGO sees battery
    and last sync, her hospital keeps the readings."""
    band = two_worlds.band
    Device.objects.filter(pk=band.pk).update(battery_pct=64, last_seen_at=timezone.now())
    made_admin = two_worlds.ngo.admin_user
    headers = bearer(login(client, made_admin.email))
    body = client.get(f"/api/ngo/bands/{band.pk}/", **headers).json()
    assert body["battery_percent"] == 64 and body["last_sync_at"] is not None
    assert body["holder_name"] == "Ayesha Bibi"
    from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, keys_in  # noqa: PLC0415

    assert keys_in(body) & CLINICAL_KEYS == set()


def test_policies_compare_tenant_variables_only():
    """Every NGO policy is fail-closed (NULLIF on its variable) and none of the
    hospital-only policies mentions the NGO variable."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename, qual FROM pg_policies WHERE schemaname = 'public' AND "
            "(tablename LIKE 'ngo_%%' OR tablename LIKE 'bands_%%' OR tablename IN ('monitoring_device', 'users_user'))"
        )
        rows = dict(cursor.fetchall())
    assert set(rows) >= {
        "ngo_ngo",
        "ngo_ngodocument",
        "ngo_ngoinforequest",
        "ngo_ngoservicearea",
        "bands_bandapplication",
        "bands_bandloan",
        "bands_bandevent",
        "bands_ngotask",
        "monitoring_device",
        "users_user",
    }
    for table, qual in rows.items():
        assert "NULLIF(current_setting('app.current_ngo_id'" in qual, table


def test_roles_are_seeded():
    from momcare_platform.core.users.models import Role

    assert Role.objects.filter(code__in=[settings.ROLE_NGO_ADMIN, settings.ROLE_NGO_COORDINATOR]).count() == 2


def test_pregnancy_unchanged_by_band_return(two_worlds, client):
    """Marking the band returned takes it off her pregnancy (pairing ends)
    without the NGO touching any hospital row."""
    headers = bearer(login(client, two_worlds.ngo.admin_user.email))
    assert client.post(f"/api/ngo/bands/{two_worlds.band.pk}/return/", **headers).status_code == 200
    band = Device.objects.get(pk=two_worlds.band.pk)
    assert band.assigned_pregnancy_id is None and band.paired_at is None
    assert band.ngo_status == Device.NGO_RETURNED
    assert Pregnancy.objects.filter(patient__user=two_worlds.mother, status="active").exists()
    assert BandLoan.objects.get(device=band).returned_at is not None


def test_her_hospital_can_take_back_an_ngo_band_lent_to_her_under_rls(two_worlds):
    """Review batch 44: the device policy has no WITH CHECK, so its USING (the
    wearer clause) is the check on UPDATE; clearing the pregnancy failed it and
    unpair, staff unassign and discharge answered 500 in production."""
    from momcare_platform.modules.pregnancy.vitals.services import unassign_device  # noqa: PLC0415

    org = two_worlds.hospital.org.pk
    with connection.cursor() as cursor:
        role = _probe_role(cursor)
        cursor.execute(f'GRANT ALL ON ALL TABLES IN SCHEMA public TO "{role}"')
        cursor.execute("SAVEPOINT as_hospital")
        try:
            cursor.execute(f'SET LOCAL ROLE "{role}"')
            cursor.execute("SELECT set_config('app.rls_bypass', '', true)")
            cursor.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
            cursor.execute("SELECT set_config('app.current_ngo_id', '', true)")
            device = Device.objects.get(pk=two_worlds.band.pk)  # seen through the wearer clause
            unassign_device(device=device)
            cursor.execute("SELECT set_config('app.rls_bypass', 'on', true)")
            assert Device.objects.get(pk=two_worlds.band.pk).assigned_pregnancy_id is None
        finally:
            cursor.execute("ROLLBACK TO SAVEPOINT as_hospital")


def test_pairing_an_ngo_band_she_already_wears_again_is_the_same_answer(two_worlds):
    """Review batch 44: a retried pair (lost response, new phone) of the NGO
    band lent to her was a 404, where a hospital band answers the same."""
    from momcare_platform.modules.pregnancy.vitals.devices import pair_device  # noqa: PLC0415

    pregnancy = two_worlds.mother.patient_profile.current_pregnancy
    device = pair_device(pregnancy=pregnancy, serial_number=two_worlds.band.serial_number, actor=two_worlds.mother)
    assert device.pk == two_worlds.band.pk and device.assigned_pregnancy_id == pregnancy.pk
