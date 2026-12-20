"""Phase 21 (N2): the community referral's closed loop -- what crosses the
boundary between an NGO and a hospital, and what never does."""

from __future__ import annotations

import json

from django.db import connection

from momcare_platform.conftest import with_onboarding_defaults
from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, keys_in
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.community.models import (
    CommunityReferral,
    CommunityReferralEvent,
    CommunityReferralLink,
)
from momcare_platform.modules.pregnancy.community.tests.conftest import (
    ACK,
    cid,
    post,
    register,
    sync,
    visit_item,
)
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

# Hospital-side keys that must never appear in anything the NGO reads (the hard
# data rule). The NGO's own screening values may: they are its own data, in its
# summary, labelled as its own.
HOSPITAL_KEYS = CLINICAL_KEYS - {
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "body_temp_f",
    "hemoglobin",
    "blood_glucose",
    "date_of_birth",
    "notes",
} | {"patient_id", "patient", "pregnancy_id", "mrn", "link", "links"}


def _referral_visit(field, member_id, **extra) -> dict:
    visit = visit_item(
        member_id,
        danger_signs=["severe_headache_blurred_vision"],
        outcome="referral",
        referral={"to_organization": str(field.hospital.org.pk), "note": "Headache since morning", "consent": ACK},
        **extra,
    )
    visit["screening"] = {"systolic_bp": 162, "diastolic_bp": 108, "hemoglobin": "9.8"}
    return visit


def _send(client, field) -> tuple[str, str]:
    headers = field.worker_auth()
    member_id = register(client, headers)
    result = sync(client, headers, [_referral_visit(field, member_id)]).json()["results"][0]
    assert result["status"] == "created", result
    return member_id, result["data"]["referral"]["id"]


def test_a_referral_from_a_home_visit_reaches_the_hospitals_inbox(client, field):
    member_id, referral_id = _send(client, field)
    referral = CommunityReferral.objects.get(pk=referral_id)
    # An emergency danger sign makes an emergency referral whatever was asked.
    assert referral.urgency == "emergency"
    assert referral.consent_text_version == "2026-12-04" and referral.consent_method == "verbal"
    assert (referral.ngo_name, referral.hospital_name) == ("Lady Health Trust", "Services Hospital")
    inbox = client.get("/api/community-referrals/", **field.hospital_admin()).json()
    assert [r["id"] for r in inbox["results"]] == [referral_id]
    row = inbox["results"][0]
    assert row["name"] == "Shazia Bibi" and row["has_ngo_screening"] is True and row["status"] == "sent"
    detail = client.get(f"/api/community-referrals/{referral_id}/", **field.hospital_admin()).json()
    screening = detail["summary"]["screening"]
    assert screening["label"].startswith("Measured by Lady Health Trust on ")
    assert "Not a hospital reading: please measure again." in screening["label"]
    assert screening["values"]["systolic_bp"] == 162
    assert detail["prefill"] == {
        "first_name": "Shazia",
        "last_name": "Bibi",
        "phone": "03211234567",
        "date_of_birth": None,
        "community_referral": referral_id,
    }
    # The NGO's sender is named to the hospital; the hospital's people never to the NGO.
    assert detail["sent_by"] == "Rubina Worker"
    # Told: the hospital admin and the care managers (no branch was named).
    told = Notification.objects.filter(notification_type="community_referral_received")
    assert set(told.values_list("recipient_id", flat=True)) == {field.hospital.admin.pk, field.care_manager.pk}
    assert all("Shazia" not in row.message for row in told)
    # The NGO sees its own referral, with the status.
    ngo = client.get(f"/api/ngo/referrals/{referral_id}/", **field.ngo_admin()).json()
    assert ngo["status"] == "sent" and ngo["hospital"]["name"] == "Services Hospital"
    assert (
        client.get("/api/patients/dashboard-kpis/", **field.hospital_admin()).json()["community_referrals_pending"]
        == 1
    )


def test_no_referral_is_sent_without_her_acknowledgement_for_it(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    for consent in ({**ACK, "acknowledged": False}, {"acknowledged": True}, {**ACK, "text_version": "old"}, None):
        visit = _referral_visit(field, member_id)
        visit["referral"]["consent"] = consent
        result = sync(client, headers, [visit]).json()["results"][0]
        assert result["status"] == "rejected", consent
    # The visit itself was not kept either: the app keeps the item to correct.
    from momcare_platform.modules.pregnancy.community.models import HomeVisit  # noqa: PLC0415

    assert HomeVisit.objects.count() == 0 and CommunityReferral.objects.count() == 0
    portal = post(
        client,
        "/api/ngo/referrals/",
        field.coordinator_auth(),
        {"member": member_id, "to_organization": str(field.hospital.org.pk), "consent": {"acknowledged": False}},
    )
    assert portal.status_code == 400


def test_the_ngo_payload_carries_no_hospital_data_even_after_enrolment(client, field):
    member_id, referral_id = _send(client, field)
    headers = field.hospital_admin()
    post(client, f"/api/community-referrals/{referral_id}/acknowledge/", headers)
    body = with_onboarding_defaults(
        {
            "first_name": "Shazia",
            "last_name": "Bibi",
            "phone": "03211234567",
            "national_id": "61101-7654321-0",
            "mrn": "MRN-SECRET-77",
            "address_line1": "House 1",
            "address_line2": "Street 2",
            "city": "Lahore",
            "state": "Punjab",
            "postal_code": "54000",
            "country": "Pakistan",
            "pregnancy": {"lmp": "2026-09-01"},
            "community_referral": referral_id,
        }
    )
    response = client.post("/api/patients/", data=json.dumps(body), content_type="application/json", **headers)
    assert response.status_code == 201, response.content
    patient = Patient.objects.get(pk=response.json()["id"])
    referral = CommunityReferral.objects.get(pk=referral_id)
    assert referral.status == "enrolled"
    link = CommunityReferralLink.objects.get(referral=referral)
    assert link.patient == patient and link.organization_id == field.hospital.org.pk
    # The NGO screening never became a reading: the one reading is the
    # first-visit labs the hospital measured itself.
    readings = VitalReading.objects.filter(pregnancy__patient=patient)
    assert readings.count() == 1
    only = readings.get()
    assert only.systolic_bp is None and only.hemoglobin is not None and float(only.hemoglobin) == 11.8
    # Everything the NGO can read about it.
    pregnancy = patient.pregnancies.get()
    secrets = {str(patient.pk), str(pregnancy.pk), "MRN-SECRET-77", "61101-7654321-0", str(link.pk)}
    payloads = [
        client.get(f"/api/ngo/referrals/{referral_id}/", **field.ngo_admin()).json(),
        client.get("/api/ngo/referrals/", **field.ngo_admin()).json(),
        client.get(f"/api/ngo/community-members/{member_id}/", **field.ngo_admin()).json(),
        client.get(f"/api/ngo/field/referrals/{referral_id}/", **field.worker_auth()).json(),
        client.get("/api/ngo/field/changes/", {"since": "2026-01-01T00:00:00Z"}, **field.worker_auth()).json(),
    ]
    for payload in payloads:
        assert not (keys_in(payload) & HOSPITAL_KEYS), keys_in(payload) & HOSPITAL_KEYS
        text = json.dumps(payload)
        assert not [s for s in secrets if s in text]
    ngo = payloads[0]
    assert ngo["status"] == "enrolled"
    assert ngo["outcome"].startswith("Enrolled at Services Hospital on ")
    # Hospital names never cross: the hospital's events carry no actor for the NGO.
    assert all(e["by"] is None for e in ngo["events"] if e["side"] == "hospital")
    # The hospital sees the patient it became.
    assert client.get(f"/api/community-referrals/{referral_id}/", **headers).json()["patient_id"] == str(patient.pk)
    # The NGO portal people were told, in words.
    updated = Notification.objects.filter(notification_type="community_referral_updated")
    assert updated.filter(recipient=field.one.admin).exists()


def test_enrolment_through_a_join_request_and_a_referral_together(client, field):
    from momcare_platform.core.patients.models import PatientJoinRequest  # noqa: PLC0415

    _member_id, referral_id = _send(client, field)
    join = PatientJoinRequest.objects.create(user=field.mother, organization=field.hospital.org)
    body = with_onboarding_defaults(
        {
            "first_name": "Shazia",
            "last_name": "Bibi",
            "address_line1": "House 1",
            "address_line2": "Street 2",
            "city": "Lahore",
            "state": "Punjab",
            "postal_code": "54000",
            "country": "Pakistan",
            "join_request": str(join.pk),
            "community_referral": referral_id,
        }
    )
    response = client.post(
        "/api/patients/", data=json.dumps(body), content_type="application/json", **field.hospital_admin()
    )
    assert response.status_code == 201, response.content
    join.refresh_from_db()
    assert join.status == "approved"
    assert CommunityReferral.objects.get(pk=referral_id).status == "enrolled"


def test_a_decided_referral_cannot_be_enrolled_and_the_onboarding_is_refused_whole(client, field):
    _member_id, referral_id = _send(client, field)
    post(
        client,
        f"/api/community-referrals/{referral_id}/outcome/",
        field.hospital_admin(),
        {"outcome": "not_enrolled", "reason": "declined_by_her"},
    )
    before = Patient.objects.count()
    body = with_onboarding_defaults(
        {
            "first_name": "Shazia",
            "last_name": "Bibi",
            "address_line1": "House 1",
            "address_line2": "Street 2",
            "city": "Lahore",
            "state": "Punjab",
            "postal_code": "54000",
            "country": "Pakistan",
            "community_referral": referral_id,
        }
    )
    response = client.post(
        "/api/patients/", data=json.dumps(body), content_type="application/json", **field.hospital_admin()
    )
    assert response.status_code == 409
    assert Patient.objects.count() == before
    # Another hospital's referral is not found from this onboarding form.
    other = client.post(
        "/api/patients/",
        data=json.dumps({**body, "community_referral": referral_id}),
        content_type="application/json",
        **field.other_hospital_admin(),
    )
    assert other.status_code == 404


def test_the_hospital_answers_only_with_a_category(client, field):
    member_id, referral_id = _send(client, field)
    headers = field.care_manager_auth()
    assert post(client, f"/api/community-referrals/{referral_id}/acknowledge/", headers).status_code == 200
    assert post(client, f"/api/community-referrals/{referral_id}/acknowledge/", headers).status_code == 409
    free_text = post(
        client,
        f"/api/community-referrals/{referral_id}/outcome/",
        headers,
        {"outcome": "not_enrolled", "reason": "she has severe pre-eclampsia"},
    )
    assert free_text.status_code == 400
    assert (
        post(client, f"/api/community-referrals/{referral_id}/outcome/", headers, {"outcome": "contacted"}).status_code
        == 200
    )
    # Enrolment is the onboarding form, never this endpoint.
    assert (
        post(client, f"/api/community-referrals/{referral_id}/outcome/", headers, {"outcome": "enrolled"}).status_code
        == 400
    )
    response = post(
        client,
        f"/api/community-referrals/{referral_id}/outcome/",
        headers,
        {"outcome": "did_not_attend", "reason": "did_not_come"},
    )
    assert response.status_code == 200
    ngo = client.get(f"/api/ngo/referrals/{referral_id}/", **field.ngo_admin()).json()
    assert ngo["status"] == "did_not_attend" and ngo["outcome_reason_label"] == "She did not come"
    assert [e["type"] for e in ngo["events"]] == ["sent", "received", "contacted", "did_not_attend"]
    # Did not attend: a follow-up task for the NGO, assigned to her worker.
    task = NgoTask.objects.get(task_type=NgoTask.TYPE_REFERRAL_FOLLOW_UP)
    assert (str(task.community_member_id), task.assigned_to, str(task.referral_id)) == (
        member_id,
        field.worker,
        referral_id,
    )
    # Clinicians read but do not work referrals.
    provider = field.provider_auth()
    assert client.get(f"/api/community-referrals/{referral_id}/", **provider).status_code == 200
    assert post(client, f"/api/community-referrals/{referral_id}/acknowledge/", provider).status_code == 403


def test_another_hospital_and_another_ngo_get_404(client, field):
    _member_id, referral_id = _send(client, field)
    assert client.get(f"/api/community-referrals/{referral_id}/", **field.other_hospital_admin()).status_code == 404
    assert (
        post(client, f"/api/community-referrals/{referral_id}/acknowledge/", field.other_hospital_admin()).status_code
        == 404
    )
    assert client.get("/api/community-referrals/", **field.other_hospital_admin()).json()["count"] == 0
    assert client.get(f"/api/ngo/referrals/{referral_id}/", **field.ngo_two_admin()).status_code == 404
    assert (
        post(
            client, f"/api/ngo/referrals/{referral_id}/cancel/", field.ngo_two_admin(), {"reason": "other"}
        ).status_code
        == 404
    )
    assert client.get(f"/api/ngo/field/referrals/{referral_id}/", **field.far_worker_auth()).status_code == 404


def test_rls_a_referral_is_visible_to_exactly_its_ngo_and_its_hospital(client, field):
    _send(client, field)
    referral = CommunityReferral.objects.get()
    referral.status = "enrolled"
    referral.save()
    patient = Patient.objects.create(
        location=field.hospital.org.locations.first() or _location(field.hospital.org),
        organization=field.hospital.org,
        first_name="Shazia",
        last_name="Bibi",
    )
    CommunityReferralLink.objects.create(organization=field.hospital.org, referral=referral, patient=patient)
    hospital, other, one, two = field.hospital.org.pk, field.other_hospital.org.pk, field.one.ngo.pk, field.two.ngo.pk
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        table = "community_communityreferral"
        seen = [
            count_as(cursor, role, table, ngo=one),
            count_as(cursor, role, table, org=hospital),
            count_as(cursor, role, table, ngo=two),
            count_as(cursor, role, table, org=other),
            count_as(cursor, role, table),
        ]
        assert seen == [1, 1, 0, 0, 0]
        events = "community_communityreferralevent"
        assert [count_as(cursor, role, events, ngo=one), count_as(cursor, role, events, ngo=two)] == [1, 0]
        assert count_as(cursor, role, events, org=hospital) == 1
        link = "community_communityreferrallink"
        # Hospital-only: its NGO can never read which patient she became.
        assert [
            count_as(cursor, role, link, org=hospital),
            count_as(cursor, role, link, ngo=one),
            count_as(cursor, role, link, org=other),
            count_as(cursor, role, link),
        ] == [1, 0, 0, 0]


def _location(org):
    from momcare_platform.core.locations.services import ensure_default_location  # noqa: PLC0415

    return ensure_default_location(org)


def test_a_hospital_that_switched_referrals_off_is_neither_offered_nor_reachable(client, field):
    ModuleRegistry.objects.create(organization=field.hospital.org, module_key="community_referrals", is_active=False)
    from momcare_platform.core.organization import features  # noqa: PLC0415

    features.clear_cache(field.hospital.org.pk)
    picker = client.get("/api/ngo/hospitals/", {"purpose": "referral"}, **field.ngo_admin()).json()
    assert [h["name"] for h in picker["results"]] == ["Mayo Clinic"]
    # The band-loan picker is unchanged.
    assert client.get("/api/ngo/hospitals/", **field.ngo_admin()).json()["count"] == 2
    assert [h["name"] for h in client.get("/api/ngo/field/hospitals/", **field.worker_auth()).json()["results"]] == [
        "Mayo Clinic"
    ]
    headers = field.worker_auth()
    member_id = register(client, headers)
    result = sync(client, headers, [_referral_visit(field, member_id)]).json()["results"][0]
    assert result["status"] == "rejected" and result["errors"]["code"] == "hospital_not_accepting"
    assert client.get("/api/community-referrals/", **field.hospital_admin()).status_code == 403
    assert (
        client.get("/api/patients/dashboard-kpis/", **field.hospital_admin()).json()["community_referrals_pending"]
        is None
    )


def test_one_open_referral_per_woman_per_hospital_and_the_ngo_may_cancel(client, field):
    member_id, referral_id = _send(client, field)
    again = post(
        client,
        "/api/ngo/referrals/",
        field.coordinator_auth(),
        {"member": member_id, "to_organization": str(field.hospital.org.pk), "consent": ACK},
    )
    assert again.status_code == 409 and again.json()["code"] == "duplicate_referral"
    elsewhere = post(
        client,
        "/api/ngo/referrals/",
        field.coordinator_auth(),
        {
            "member": member_id,
            "to_organization": str(field.other_hospital.org.pk),
            "consent": ACK,
            "urgency": "urgent",
        },
    )
    assert elsewhere.status_code == 201, elsewhere.content
    assert elsewhere.json()["reasons"] == [
        {"kind": "routine_booking", "code": "routine_booking", "label": "Routine booking"}
    ]
    cancelled = post(
        client, f"/api/ngo/referrals/{referral_id}/cancel/", field.coordinator_auth(), {"reason": "went_elsewhere"}
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert (
        post(
            client, f"/api/ngo/referrals/{referral_id}/cancel/", field.coordinator_auth(), {"reason": "other"}
        ).status_code
        == 409
    )
    # Cancelled: the hospital can no longer act on it.
    assert (
        post(client, f"/api/community-referrals/{referral_id}/acknowledge/", field.hospital_admin()).status_code == 409
    )


def test_withdrawn_consent_cancels_an_unread_referral_and_strips_who_she_is(client, field):
    member_id, referral_id = _send(client, field)
    post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )
    referral = CommunityReferral.objects.get(pk=referral_id)
    assert referral.status == "cancelled" and referral.outcome_reason == "consent_withdrawn"
    assert "name" not in referral.summary and "phone" not in referral.summary
    assert referral.summary["deidentified"] is True
    detail = client.get(f"/api/community-referrals/{referral_id}/", **field.hospital_admin()).json()
    assert detail["name"] is None and detail["prefill"]["first_name"] is None


def test_a_standalone_referral_sync_item_is_idempotent(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    item = {
        "type": "referral",
        "client_id": cid(),
        "member": member_id,
        "to_organization": str(field.hospital.org.pk),
        "urgency": "routine",
        "consent": ACK,
    }
    first = sync(client, headers, [item]).json()["results"][0]
    again = sync(client, headers, [item]).json()["results"][0]
    assert (first["status"], again["status"], first["id"]) == ("created", "duplicate", again["id"])
    assert CommunityReferral.objects.count() == 1
    assert CommunityReferralEvent.objects.count() == 1
    listing = client.get("/api/ngo/field/referrals/", **headers).json()
    assert [r["id"] for r in listing["results"]] == [first["id"]]


def test_a_referral_to_a_branch_tells_that_branchs_care_managers(client, field, make_staff):
    from django.conf import settings  # noqa: PLC0415

    from momcare_platform.core.locations.models import Location  # noqa: PLC0415

    branch = Location.objects.create(organization=field.hospital.org, name="Gulberg Branch")
    elsewhere = make_staff(field.hospital.org, settings.ROLE_CARE_MANAGER, "cm2@services.test")
    field.care_manager.locations.add(branch)
    headers = field.worker_auth()
    member_id = register(client, headers)
    visit = _referral_visit(field, member_id)
    visit["referral"]["to_location"] = str(branch.pk)
    assert sync(client, headers, [visit]).json()["results"][0]["status"] == "created"
    told = set(
        Notification.objects.filter(notification_type="community_referral_received").values_list(
            "recipient_id", flat=True
        )
    )
    assert told == {field.hospital.admin.pk, field.care_manager.pk}
    assert elsewhere.pk not in told
    # The other care manager (no branch) does not see the branch's referral.
    from momcare_platform.conftest import DEFAULT_PASSWORD  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.community.tests.conftest import login  # noqa: PLC0415

    other = login(client, elsewhere.email, DEFAULT_PASSWORD)
    assert client.get("/api/community-referrals/", **other).json()["count"] == 0
    assert client.get("/api/community-referrals/", **field.care_manager_auth()).json()["count"] == 1
    wrong_branch = _referral_visit(field, member_id)
    wrong_branch["referral"]["to_organization"] = str(field.other_hospital.org.pk)
    wrong_branch["referral"]["to_location"] = str(branch.pk)
    result = sync(client, headers, [wrong_branch]).json()["results"][0]
    assert result["status"] == "rejected" and result["errors"]["code"] == "location_not_found"


def test_a_referral_decided_while_the_form_was_saved_undoes_the_onboarding(client, field, monkeypatch):
    """The race: the referral was open when the form was opened and decided
    before the save reached ``mark_enrolled``. The onboarding and the
    enrolment are one transaction, so no patient is left behind."""
    from momcare_platform.modules.pregnancy.community import referrals  # noqa: PLC0415

    _member_id, referral_id = _send(client, field)
    opened = CommunityReferral.objects.get(pk=referral_id)
    CommunityReferral.objects.filter(pk=referral_id).update(status="closed")
    # The view resolved it while it was still open (the race).
    monkeypatch.setattr(referrals, "referral_for_onboarding", lambda org_id, raw, user=None: opened)
    before = Patient.objects.count()
    body = with_onboarding_defaults(
        {
            "first_name": "Shazia",
            "last_name": "Bibi",
            "address_line1": "House 1",
            "address_line2": "Street 2",
            "city": "Lahore",
            "state": "Punjab",
            "postal_code": "54000",
            "country": "Pakistan",
            "pregnancy": {"lmp": "2026-09-01"},
            "community_referral": referral_id,
        }
    )
    response = client.post(
        "/api/patients/", data=json.dumps(body), content_type="application/json", **field.hospital_admin()
    )
    assert response.status_code == 409, response.content
    assert Patient.objects.count() == before
    assert not CommunityReferralLink.objects.exists()


def test_did_not_attend_after_she_withdrew_opens_no_ngo_task(client, field):
    """She withdrew community_outreach after the hospital received the referral:
    outreach to her has ended, so 'did not attend' must not set a worker on her."""
    member_id, referral_id = _send(client, field)
    headers = field.care_manager_auth()
    assert post(client, f"/api/community-referrals/{referral_id}/acknowledge/", headers).status_code == 200
    post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )
    response = post(
        client,
        f"/api/community-referrals/{referral_id}/outcome/",
        headers,
        {"outcome": "did_not_attend", "reason": "did_not_come"},
    )

    assert response.status_code == 200, response.content
    assert not NgoTask.objects.filter(
        task_type=NgoTask.TYPE_REFERRAL_FOLLOW_UP, status__in=NgoTask.OPEN_STATUSES
    ).exists()
